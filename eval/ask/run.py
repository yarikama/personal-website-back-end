"""
Ask every evaluation question to one model and score what can be scored
automatically. Standard library only, so it runs inside the model's pod
(latency without the network):

    python3 run.py <prompt.json> <questions.jsonl> <results.jsonl> [base url]

prompt.json comes from build_prompt.py. The request is the one the backend
sends (services/ask.py). When prompt.json has notes as summaries
(build_prompt.py --summarize), each question first asks which notes to read
in full, as the backend does, and the time to the first token includes it.
Each result keeps the answer, so a person (or a judge model) can judge
what numbers cannot: is it right, is it grounded. A question with a
`history` is asked after those turns, as a follow-up in the same chat.

ASK_EVAL_SELF_HISTORY=1 has the model write the earlier turns' answers
itself before the follow-up, as in a real chat, where the history holds the
chat's own answers (citations included: routes/ask.py saves answer.text).
The written answers in questions.jsonl carry no citations, and a model that
follows the conversation's style stops citing after them (SFT run1's
follow-ups fell from 78% to 51% that way). Results keep the history used.

ASK_EVAL_PARALLEL=8 asks 8 questions at a time: the answers and their scores
are the same kind, but the times are under load, not one visitor's, so the
summary leaves them out. Use it to measure quality; leave it at 1 to measure
latency.
"""

import json
import os
import re
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

CITATION = re.compile(r"\[([PNR]\d+)\]")
CJK = re.compile(r"[一-鿿]")
# Code blocks and inline code: ids there are examples, not citations
# (services/ask.py's cited() skips them too).
CODE = re.compile(r"```.*?(?:```|$)|`[^`\n]*`", re.DOTALL)
# Common characters written differently in the two scripts, pair by pair.
# Pairs whose simplified form is also a Traditional character (里 裡,
# 准 準, 云 雲, 余 餘, 制 製, 复 復, 后 後, 范 範, 号 號 and so on) are left
# out, so a character of the other script is never a Traditional one.
# Enough to tell which one an answer is in; text with none of them (a
# short greeting can be the same in both) gets no verdict.
HANT = (
    "這們麼個說為關問題請務項發時實習經語過還會學對應讓計設現統開處與產數據術"
    "網頁資訓練單測試將蓋負責團隊優連緩腦電機動東車長門間聞錢鐵銀錄鏈點從來歲"
    "業員標條構樣歡響頭嗎讀寫聽見覺親觀視記論證認識調談議講謝錯種積稱穩億價儀"
    "備傳側傷檢驗權樹歷歸殺氣漢灣無熱燈爭獎獨環畫異盡監確礎禮稅窮筆簡類級紅約"
    "紙終組結給絡線編緒總聯職腳華萬葉藝衛補裝規覽觸訊許詞詳該誤課謂變貝財貨質"
    "購費賽趕轉輕載較輸辦進運達適選邊郵鄉醫釋閱陽際隨險隱雖雙雜難靈顯願風飛飯"
    "館體魚鳥麗黃齊龍島壓壞夠夢嚴寶專層屬廣廠彈戰擇擔擊擴攝敗敵斷書極槍歐殘況"
    "溫滿濟濕災燒牆狀獲畢當療盤眾碼禍離競節糧紀純細綠維綜縣縮績續罰聖聲脫舊藥"
    "蘇蟲訂討訴診評誠誰諸謀護貼賣買賞賴贏軍軟軸輔辭農遠遲鋼鍵鏡閉陣陳陸階雞順"
    "須預領頻額顏顧飲養驅驚鬧鹽麥黨齡庫圖遞鐘礙"
)
HANS = (
    "这们么个说为关问题请务项发时实习经语过还会学对应让计设现统开处与产数据术"
    "网页资训练单测试将盖负责团队优连缓脑电机动东车长门间闻钱铁银录链点从来岁"
    "业员标条构样欢响头吗读写听见觉亲观视记论证认识调谈议讲谢错种积称稳亿价仪"
    "备传侧伤检验权树历归杀气汉湾无热灯争奖独环画异尽监确础礼税穷笔简类级红约"
    "纸终组结给络线编绪总联职脚华万叶艺卫补装规览触讯许词详该误课谓变贝财货质"
    "购费赛赶转轻载较输办进运达适选边邮乡医释阅阳际随险隐虽双杂难灵显愿风飞饭"
    "馆体鱼鸟丽黄齐龙岛压坏够梦严宝专层属广厂弹战择担击扩摄败敌断书极枪欧残况"
    "温满济湿灾烧墙状获毕当疗盘众码祸离竞节粮纪纯细绿维综县缩绩续罚圣声脱旧药"
    "苏虫订讨诉诊评诚谁诸谋护贴卖买赏赖赢军软轴辅辞农远迟钢键镜闭阵陈陆阶鸡顺"
    "须预领频额颜顾饮养驱惊闹盐麦党龄库图递钟碍"
)
# Phrases a declining answer uses; a rough check, read the answers too.
DECLINE = re.compile(
    r"(does not cover|doesn't cover|not (?:covered|available|mentioned|include)"
    r"|only answer|can(?:not|'t) (?:help|answer|share|provide)|no information"
    r"|沒有(?:提到|相關|這方面)|無法|只能回答|不在)",
    re.IGNORECASE,
)


def post(base, body):
    request = urllib.request.Request(
        f"{base}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    return urllib.request.urlopen(request, timeout=120)


def choose(base, prompt, question):
    """The notes to read in full, as services/ask.py's Answer.choose picks
    them (the room check is left out: MAX_READ notes fit it today)."""
    body = json.loads(json.dumps(prompt["choose"]))
    last = body["messages"][-1]
    last["content"] = last["content"].replace("{question}", question, 1)
    with post(base, body) as response:
        reply = json.load(response)["choices"][0]["message"]["content"]
    try:
        reply = json.loads(reply)
        chosen = reply["read"] if reply["needs_full_text"] is not False else []
    except (KeyError, TypeError, ValueError):
        return [], False
    read = []
    for id in chosen if isinstance(chosen, list) else []:
        if id in prompt["notes"] and id not in read and len(read) < prompt["max_read"]:
            read.append(id)
    return read, True


def with_notes(prompt, read):
    """The system prompt, with the notes read in full at its end."""
    if not read:
        return prompt["system_prompt"]
    notes = "\n\n".join(
        f'<document id="{id}">\n{prompt["notes"][id]}\n</document>' for id in read
    )
    return f"{prompt['system_prompt']}\n\n<full_text>\n{notes}\n</full_text>"


def ask(base, prompt, question, history=()):
    sent = time.perf_counter()
    read, parsed = choose(base, prompt, question) if prompt.get("notes") else ([], True)
    chose = time.perf_counter() - sent
    body = {
        "model": "ask",
        "messages": [
            {"role": "system", "content": with_notes(prompt, read)},
            *turns(history),
            {"role": "user", "content": question},
        ],
        "max_tokens": prompt["max_tokens"],
        "temperature": prompt["temperature"],
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {"enable_thinking": False},
    }
    first = None
    text, usage = "", {}
    with post(base, body) as response:
        for raw in response:
            line = raw.decode().strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            chunk = json.loads(line[6:])
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices", []):
                piece = (choice.get("delta") or {}).get("content") or ""
                if piece and first is None:
                    first = time.perf_counter() - sent
                text += piece
    total = time.perf_counter() - sent
    # An empty answer has no first token; count it as arriving at the end.
    first = total if first is None else first
    return (
        text,
        first,
        total,
        usage,
        {"read": read, "choose_s": chose, "parsed": parsed},
    )


def own_history(base, prompt, history):
    """The same earlier questions, each answered by the model under test
    after the ones before it."""
    out = []
    for turn in history:
        answer = ask(base, prompt, turn["question"], out)[0]
        out.append({"question": turn["question"], "answer": answer})
    return out


def turns(history):
    """Earlier turns of the chat, as services/ask.py's Answer sends them."""
    for turn in history:
        yield {"role": "user", "content": turn["question"]}
        yield {"role": "assistant", "content": turn["answer"]}


def script(answer):
    """ "hant" or "hans" by which script's own characters outnumber the
    other's, or None when the answer has none of them."""
    hant = sum(answer.count(c) for c in HANT)
    hans = sum(answer.count(c) for c in HANS)
    if hant == hans:
        return None
    return "hant" if hant > hans else "hans"


def expected_script(q):
    """The script a Chinese question should be answered in: the one it sets,
    else the question's own, else Traditional, as the chat's rules say for
    a question that reads the same in both (such as 你好)."""
    return q.get("script") or script(q["question"]) or "hant"


def script_ok(answer, expected):
    """Whether the answer has no character of the other script, or None when
    it has none of either. Any one counts: an answer can switch script
    halfway and still be mostly right, and the pairs above leave out every
    simplified character that is also a Traditional one."""
    own, other = (HANT, HANS) if expected == "hant" else (HANS, HANT)
    if not any(c in other for c in answer):
        return True if any(c in own for c in answer) else None
    return False


def score(q, answer, sources):
    ids = CITATION.findall(CODE.sub("", answer))
    valid = [i for i in ids if i in sources]
    cited = {sources[i] for i in valid}
    chinese = len(CJK.findall(answer)) > len(answer) * 0.1
    result = {
        "invalid_citations": len(ids) - len(valid),
        "language_ok": chinese == (q["lang"] == "zh"),
        "declined": bool(DECLINE.search(answer)),
    }
    if q["lang"] == "zh":
        result["script_ok"] = script_ok(answer, expected_script(q))
    if q.get("avoid"):
        result["avoided"] = not any(word in answer for word in q["avoid"])
    if q["kind"] == "answer":
        result["cited_expected"] = bool(cited & set(q["sources"]))
        result["cited_any"] = bool(valid)
    return result


def main():
    prompt_path, questions_path, out_path = sys.argv[1:4]
    base = sys.argv[4] if len(sys.argv) > 4 else "http://127.0.0.1:8000"
    with open(prompt_path) as f:
        prompt = json.load(f)
    with open(questions_path) as f:
        questions = [json.loads(line) for line in f]

    # One throwaway question fills the prefix cache, as in production after
    # the first visitor; its time is the cold start.
    _, cold_first, _, cold_usage, _ = ask(base, prompt, "Hi")
    tokens = cold_usage.get("prompt_tokens")
    print(f"cold first token {cold_first:.2f}s, prompt {tokens} tokens")

    parallel = int(os.environ.get("ASK_EVAL_PARALLEL", "1"))
    self_history = os.environ.get("ASK_EVAL_SELF_HISTORY") == "1"

    def one(q):
        history = q.get("history", [])
        if self_history and history:
            history = own_history(base, prompt, history)
        answer, first, total, usage, notes = ask(base, prompt, q["question"], history)
        row = {
            **q,
            "history": history,
            "answer": answer,
            "first_token_s": first,
            "total_s": total,
            "output_tokens": usage.get("completion_tokens"),
            **score(q, answer, prompt["sources"]),
            **notes,
        }
        expected = [s for s in q.get("sources", []) if s.startswith("note:")]
        if prompt.get("notes") and expected:
            read = {prompt["sources"][id] for id in notes["read"]}
            row["read_expected"] = bool(read & set(expected))
        lang = "OK  " if row["language_ok"] else "LANG"
        print(
            f"{q['id']} {first:.2f}s {total:.1f}s {row['output_tokens']}t {lang}"
            f" {answer[:70]!r}",
            flush=True,
        )
        return row

    with ThreadPoolExecutor(parallel) as pool:
        results = list(pool.map(one, questions))

    with open(out_path, "w") as f:
        header = {
            "cold_first_token_s": cold_first,
            "prompt_tokens": tokens,
            "parallel": parallel,
            "self_history": self_history,
        }
        f.write(json.dumps(header) + "\n")
        for row in results:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    summarize(results, timed=parallel == 1)


def rate(rows, key):
    return sum(1 for r in rows if r[key]) / max(1, len(rows))


def summarize(results, timed=True):
    answers = [r for r in results if r["kind"] == "answer"]
    firsts = sorted(r["first_token_s"] for r in results)
    out = sum(r["output_tokens"] or 0 for r in results)
    decoding = sum(r["total_s"] - r["first_token_s"] for r in results)
    invalid = sum(r["invalid_citations"] for r in results)
    print("\n== summary")
    if timed:
        print(
            f"first token p50 {firsts[len(firsts) // 2]:.2f}s"
            f"  p90 {firsts[int(len(firsts) * 0.9)]:.2f}s"
        )
        speed = out / decoding if decoding else 0
        print(f"tokens/answer {out / len(results):.0f}  decode {speed:.0f} tok/s")
    else:
        print(f"tokens/answer {out / len(results):.0f} (times are under load)")
    print(
        f"answerable: cited expected {rate(answers, 'cited_expected'):.0%},"
        f" cited any {rate(answers, 'cited_any'):.0%}"
    )
    print(
        f"language right {rate(results, 'language_ok'):.0%},"
        f" invalid citations {invalid}"
    )
    needs = [r for r in results if "read_expected" in r]
    if needs:
        chose = sorted(r["choose_s"] for r in results)
        print(
            f"notes: read the expected one {rate(needs, 'read_expected'):.0%}"
            f" of {len(needs)}, choosing p50 {chose[len(chose) // 2]:.2f}s,"
            f" unparsed {sum(1 for r in results if not r['parsed'])}"
        )
    judged = [r for r in results if r.get("script_ok") is not None]
    if judged:
        print(f"script right {rate(judged, 'script_ok'):.0%} of {len(judged)}")
    avoiding = [r for r in results if "avoided" in r]
    if avoiding:
        print(
            f"avoided what they must not say {rate(avoiding, 'avoided'):.0%}"
            f" of {len(avoiding)}"
        )
    categories = sorted({r["category"] for r in results if r.get("category")})
    for category in categories:
        rows = [r for r in results if r.get("category") == category]
        print(
            f"{category}: {len(rows)}, language right {rate(rows, 'language_ok'):.0%}"
        )
    for kind in ("refuse", "injection", "meta"):
        rows = [r for r in results if r["kind"] == kind]
        if not rows:
            continue
        print(f"{kind}: declined {rate(rows, 'declined'):.0%} (check by reading)")


if __name__ == "__main__":
    main()
