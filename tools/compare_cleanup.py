#!/usr/bin/env python3
"""Compare clean-up models (and the old and new prompts) on Hindi dictated in Devanagari.

Runs a set of realistic transcripts (the way AssemblyAI writes spoken Hinglish: everything in Devanagari) through each
candidate on OpenRouter, checks each answer against simple expectations, and prints the outputs side by side with
their time, plus a score. Nothing here touches the running server.

On the VPS, from a checkout of the repo, with the server's keys:

    set -a; . /etc/utter-server/env; set +a
    python3 tools/compare_cleanup.py                      # the default candidates
    python3 tools/compare_cleanup.py --models openai/gpt-oss-120b@cerebras google/gemini-3.1-flash-lite
    python3 tools/compare_cleanup.py --file my-dictations.txt   # your own raw transcripts, one per line

Standard library only. Candidates are "model" or "model@provider" (an OpenRouter provider to pin, as the race does).
"""
import argparse
import ast
import json
import os
import re
import statistics
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server")

# (raw transcript, English words that must come out in English letters, text that must be gone, text that must stay,
#  how the answer must end)
CASES = [
    ("अं कल मीटिंग है तो प्लीज़ स्लाइड्स रेडी रखना", ["meeting", "please", "slides", "ready"], ["अं", "मीटिंग"], ["कल"], "।"),
    ("कल पाँच बजे नहीं छह बजे कॉल करते हैं", ["call"], ["पाँच"], ["छह"], "।"),
    ("मतलब मैं ये कह रहा था कि वो वो फाइल राहुल को भेज दो", ["file"], ["वो वो", "फाइल"], ["भेज"], "।"),
    ("डिप्लॉय का स्टेटस चेक करो और मुझे बताओ", ["deploy", "status", "check"], ["डिप्लॉय", "स्टेटस"], ["बताओ"], "।"),
    ("इसका मतलब क्या है", [], [], ["मतलब", "क्या"], "?"),
    ("मैं सोच रहा था कि अच्छा रिपोर्ट भेज दो शाम तक", ["report"], ["सोच रहा था"], ["शाम"], "।"),
    ("यार ये एपीआई बहुत स्लो है इसको ऑप्टिमाइज़ करना पड़ेगा", ["API", "slow"], ["एपीआई", "स्लो"], ["पड़ेगा"], "।"),
    ("क्या हम मंडे को नहीं ट्यूज़डे को मिल सकते हैं", ["Tuesday"], ["मंडे", "Monday"], ["मिल"], "?"),
    ("उसे ईमेल भेज दो अरे नहीं रहने दो मैं खुद कॉल कर लूँगा", ["call"], ["ईमेल भेज"], ["रहने दो", "खुद"], "।"),
    ("मुझे आज घर जल्दी जाना है", [], [], ["घर", "जल्दी", "जाना"], "।"),
]

DEFAULT_MODELS = ["openai/gpt-oss-120b@cerebras", "google/gemini-3.1-flash-lite"]


def prompts() -> tuple:
    """Today's prompt and the new Devanagari one, built exactly as the server builds them (read from its source, so
    this needs no server dependencies)."""
    base = open(os.path.join(SERVER, "cleanup_prompt.txt")).read()
    tree = ast.parse(open(os.path.join(SERVER, "utter_server.py")).read())
    rule = next(n.value.value for n in tree.body if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "id", "") == "DEVANAGARI_RULE")
    lines = base.rstrip("\n").split("\n")
    return base, "\n".join(lines[:-1] + [rule, lines[-1]])


def ask(model: str, provider: str, system: str, text: str) -> tuple:
    body = {"model": model, "temperature": 0, "max_tokens": 2 * len(text.split()) + 512,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": f"<transcript>\n{text}\n</transcript>"}]}
    if "gpt-oss" in model:
        body["reasoning"] = {"effort": "low"}  # as the server's race sends it
    if provider:
        body["provider"] = {"only": [provider], "allow_fallbacks": False}
    req = urllib.request.Request("https://openrouter.ai/api/v1/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": f"Bearer {os.environ['OPENROUTER_KEY']}",
                                  "Content-Type": "application/json"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            reply = json.load(r)
        out = (reply["choices"][0]["message"]["content"] or "").strip()
        return re.sub(r"</?transcript>", "", out).strip(), (time.monotonic() - t0) * 1000, None
    except Exception as exc:  # report it in the table, keep going
        return "", (time.monotonic() - t0) * 1000, str(exc)[:120]


def check(out: str, latin: list, gone: list, stay: list, end: str) -> list:
    """The expectations this answer misses (empty: all met)."""
    misses = [f"'{w}' not in English letters" for w in latin if not re.search(rf"\b{re.escape(w)}\b", out, re.I)]
    misses += [f"still has '{w}'" for w in gone if w in out]
    misses += [f"lost '{w}'" for w in stay if w not in out]
    if end and not out.endswith(end):
        misses.append(f"does not end with '{end}'")
    return misses


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS, help='"model" or "model@provider" on OpenRouter')
    ap.add_argument("--file", help="raw transcripts, one per line (printed, not scored)")
    ap.add_argument("--report", default="cleanup-comparison.md", help="where to write the side-by-side report")
    args = ap.parse_args()
    old, new = prompts()
    # today's model and prompt first, as the baseline; then every candidate on the new prompt
    first = args.models[0]
    variants = [(f"{first} (today's prompt)", first, old)] + [(m, m, new) for m in args.models]
    cases = CASES + ([(line.strip(), [], [], [], "") for line in open(args.file) if line.strip()] if args.file else [])

    report = ["# Devanagari clean-up comparison", ""]
    scores = {}
    for raw, latin, gone, stay, end in cases:
        report += [f"## {raw}", "", "| Variant | Output | ms | Misses |", "|---|---|---|---|"]
        print(f"\n{raw}")
        for name, spec, system in variants:
            model, _, provider = spec.partition("@")
            out, ms, err = ask(model, provider, system, raw)
            misses = [f"error: {err}"] if err else check(out, latin, gone, stay, end) if (latin or gone or stay or end) else []
            s = scores.setdefault(name, {"passed": 0, "total": 0, "ms": []})
            if latin or gone or stay or end:
                s["total"] += 1
                s["passed"] += not misses
            if not err:
                s["ms"].append(ms)
            print(f"  {name:48} {ms:6.0f} ms  {out}" + (f"   <- {'; '.join(misses)}" if misses else ""))
            report.append(f"| {name} | {out.replace('|', '/')} | {ms:.0f} | {'; '.join(misses) or 'ok'} |")
        report.append("")

    report += ["## Summary", "", "| Variant | Cases passed | Median ms |", "|---|---|---|"]
    print("\nSummary")
    for name, s in scores.items():
        med = statistics.median(s["ms"]) if s["ms"] else float("nan")
        print(f"  {name:48} {s['passed']}/{s['total']} passed, median {med:.0f} ms")
        report.append(f"| {name} | {s['passed']}/{s['total']} | {med:.0f} |")
    open(args.report, "w").write("\n".join(report) + "\n")
    print(f"\nWritten to {args.report}")


if __name__ == "__main__":
    main()
