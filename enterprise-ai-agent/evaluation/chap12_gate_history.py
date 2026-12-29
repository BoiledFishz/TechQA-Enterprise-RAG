"""How trustworthy is the release gate? Replays stored runs; calls no model.

    python -m evaluation.chap12_gate_history

1. decisions  `upgrade` on every comparison of rounds 7-12 and E6-E11 against the verdict
              recorded at the time (tune/real_config.json).
2. reruns     `regression` on every pair of runs of one configuration. Nothing was changed on
              purpose, so a BLOCK is a false alarm or an effect of the environment: these runs
              differ in Ollama version. Pairs share runs and are not independent.
3. power      exact probabilities for a task set like the tune split. Each task independently
              becomes a win, a loss or stays as it was; losses are split between answerable and
              unanswerable questions as in the recorded comparisons. Only the net and lost
              rules are modelled, so real pass rates are at most these.
Writes results/chap12/gate_history.{json,md}. Thresholds are not changed by the outcome.
"""

from __future__ import annotations

import itertools
import json
import math
from pathlib import Path
from typing import Any

from evaluation.chap12_paired import RESULTS
from evaluation.chap12_release_gate import MAX_LOST, MIN_NET, decide, read

CONFIG = Path(__file__).resolve().parent / "chap12/tune/real_config.json"
R9 = "tune_real_r9_judged14"
# Section in real_config.json -> (baseline, {variant key: run})
VARIANTS = {
    "round10": (R9, {"fused30": "tune_real_r10_fused30", "fused50": "tune_real_r10_fused50"}),
    "round11": (R9, {"max30": "tune_real_r11_max30"}),
    "round12": (R9, {"s14": "tune_real_r12_s14", "s14max": "tune_real_r12_s14max"}),
    "e6": ("tune_real_e6_base", {"e5": "tune_real_e6_e5", "e5fb": "tune_real_e6_e5fb"}),
    "e7": ("tune_real_e6_base", {"b2400": "tune_real_e7_b2400", "b3200": "tune_real_e7_b3200"}),
    "e8": ("tune_real_e8_base", {k: f"tune_real_e8_{k}" for k in ("v2", "q72", "l70", "gpt")}),
}
SINGLE = {"round7": ("tune_real_r7_base", "tune_real_r7_strict"),
          "round8": ("tune_real_r8_base", "tune_real_r8_judged"),
          "round9": ("tune_real_r9_base", R9)}
RERUNS = {  # same configuration, in time order, with the Ollama version recorded in tasks.md
    "adopted (7B selects, 14B judges)": [
        (R9, "0.40.9"), ("tune_real_e6_base", "0.40.13"), ("tune_real_e8_base", "0.40.14"),
        ("tune_real_e9_base", "0.40.15"), ("tune_real_e10_base", "0.40.21")],
    "previous (7B only)": [
        ("tune_real_critic", "0.40.6"), ("tune_real_r4_base", "0.40.6"),
        ("tune_real_r7_base", "0.40.7"), ("tune_real_r8_base", "0.40.8"),
        ("tune_real_r9_base", "0.40.9")],
}


def recorded() -> list[tuple[str, str, str, bool, dict[str, Any]]]:
    """(name, baseline, candidate, passed at the time, recorded pair)."""
    c = json.loads(CONFIG.read_text("utf-8-sig"))
    out = [(s, b, v, c[s]["adopted"], c[s]["paired"] | {
        "lost": c[s]["correct_answerable_lost"]}) for s, (b, v) in SINGLE.items()]
    for section, (base, runs) in VARIANTS.items():
        for k, run in runs.items():
            v = c[section]["variants"][k]
            out.append((f"{section}/{k}", base, run, v.get("eligible", v.get("passes_rule")),
                        v["paired"] | {"lost": v["correct_answerable_lost"]}))
    for section, run in (("e9", "tune_real_e9_e5q72"), ("e9b", "tune_real_e9b_e5q72")):
        v = c[section]["vs_base"]
        out.append((section, "tune_real_e9_base", run, v["would_pass"],
                    v["paired"] | {"lost": v["correct_answerable_lost"]}))
    for section in ("e10", "e10b", "e11"):
        for run, view in c[section]["runs"].items():
            v = view.get("paired_vs_base")
            if v:
                out.append((f"{section}/{run.rsplit('_', 1)[1]}", "tune_real_e10_base", run,
                            v["would_pass"], v | {"lost": v["correct_answerable_lost"]}))
    return out


def decisions() -> list[dict[str, Any]]:
    out = []
    for name, base, run, passed, then in recorded():
        report = decide(read(base), read(run), "upgrade")
        m = report.get("measured")
        out.append({
            "comparison": name, "base": base, "candidate": run, "recorded_pass": passed,
            "gate": report["verdict"], "problems": report.get("problems", []),
            "wins": then["wins"], "losses": then["losses"], "lost_answerable": then["lost"],
            "same_verdict": (report["verdict"] == "PASS") == passed,
            "same_numbers": None if m is None else
            (m["wins"], m["losses"], m["lost_answerable"]) ==
            (then["wins"], then["losses"], then["lost"]),
            "blocked_by": [c["check"] for c in report.get("checks", []) if not c["passed"]]})
    return out


def reruns() -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for group, runs in RERUNS.items():
        out[group] = []
        for (a, va), (b, vb) in itertools.combinations(runs, 2):
            report = decide(read(a), read(b), "regression")
            m = report["measured"]
            out[group].append({
                "base": a, "candidate": b, "ollama": [va, vb], "gate": report["verdict"],
                **{k: m[k] for k in ("wins", "losses", "net", "lost_answerable")},
                "blocked_by": [c["check"] for c in report["checks"] if not c["passed"]]})
    return out


def pass_probability(tasks: int, win: float, lose_y: float, lose_n: float, min_net: int,
                     max_lost: int) -> float:
    """P(wins - losses >= min_net and answerable losses <= max_lost), multinomial, exact."""
    def log_pmf(k: int, n: int, p: float) -> float:
        if p <= 0 or p >= 1:
            return 0.0 if k == (0 if p <= 0 else n) else -math.inf
        return (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                + k * math.log(p) + (n - k) * math.log1p(-p))

    total = 0.0
    for y in range(min(max_lost, tasks) + 1):
        left = tasks - y
        p_y = math.exp(log_pmf(y, tasks, lose_y))
        for n in range(left + 1):
            p_n = math.exp(log_pmf(n, left, lose_n / (1 - lose_y)))
            rest, p_win = left - n, win / (1 - lose_y - lose_n)
            if p_n < 1e-15:
                continue
            total += p_y * p_n * sum(math.exp(log_pmf(w, rest, p_win))
                                     for w in range(max(0, min_net + y + n), rest + 1))
    return total


def power(share_y: float, churns: tuple[int, ...] = (6, 12, 20)) -> list[dict[str, Any]]:
    """Changed tasks and true net are per 150 tasks."""
    out = []
    for churn in churns:
        for net in (-10, -5, 0, 5, 10, 15):
            if abs(net) > churn:
                continue
            win, lose = (churn + net) / 300, (churn - net) / 300
            row: dict[str, Any] = {"changed_per_150": churn, "true_net_per_150": net}
            for mode in ("upgrade", "regression"):
                row[mode] = round(pass_probability(150, win, lose * share_y,
                                                   lose * (1 - share_y), MIN_NET[mode],
                                                   MAX_LOST), 3)
            out.append(row)
    return out


def by_size(share_y: float, churn: int = 12) -> list[dict[str, Any]]:
    """The upgrade rule on larger task sets, with both limits scaled in proportion."""
    out = []
    for tasks in (150, 300, 600):
        k = tasks // 150
        row: dict[str, Any] = {"tasks": tasks, "min_net": MIN_NET["upgrade"] * k,
                               "max_lost": MAX_LOST * k}
        for net in (0, 5, 10):
            lose = (churn - net) / 300
            row[f"net_{net}"] = round(pass_probability(
                tasks, (churn + net) / 300, lose * share_y, lose * (1 - share_y),
                row["min_net"], row["max_lost"]), 3)
        out.append(row)
    return out


def markdown(r: dict[str, Any]) -> str:
    d, md = r["decisions"], ["# 准出检查的历史回放", "",
                             "不调用模型，只读已有运行记录。生成：`python -m "
                             "evaluation.chap12_gate_history`。", "",
                             "## 1. 升级规则与当时记录的结论", "",
                             "| 比较 | 赢/输 | 丢失可回答题 | 当时 | 现在 | 拦下的原因 |",
                             "| --- | --- | --- | --- | --- | --- |"]
    for x in d:
        md.append(f"| {x['comparison']} | {x['wins']}/{x['losses']} | {x['lost_answerable']} | "
                  f"{'通过' if x['recorded_pass'] else '不通过'} | {x['gate']} | "
                  f"{'; '.join(x['blocked_by'] or x['problems']) or '—'} |")
    md += ["", f"结论一致 {sum(x['same_verdict'] for x in d)}/{len(d)}；可比的比较中数字一致 "
           f"{sum(x['same_numbers'] is True for x in d)}/"
           f"{sum(x['same_numbers'] is not None for x in d)}。INVALID 的几次当时也没有通过："
           "“错误超过 8 题不可比”是 E9b 才加的，这里一并套用。", "",
           "## 2. 同一配置重跑", ""]
    for group, pairs in r["reruns"].items():
        md += [f"### {group}", "", "| 基线 → 候选 | Ollama | 赢/输 | 丢失 | 判定 | 原因 |",
               "| --- | --- | --- | --- | --- | --- |"]
        for x in pairs:
            md.append(f"| {x['base']} → {x['candidate']} | {' → '.join(x['ollama'])} | "
                      f"{x['wins']}/{x['losses']} | {x['lost_answerable']} | {x['gate']} | "
                      f"{'; '.join(x['blocked_by']) or '—'} |")
        md.append("")
    md += ["两两比较共用同一批运行，不是独立样本，不能当成误报率。", "",
           "## 3. 150 题能分辨多大的差别", "",
           f"模型假设：各题独立翻转；输的题里可回答题占 {r['share_y']:.0%}（历史比较合计）。"
           "只算净胜和丢失两条规则，其他条款只会让通过率更低。", "",
           "| 平均翻转题数 | 真实净增（题/150） | 升级规则通过 | 不变差规则通过 |",
           "| --- | --- | --- | --- |"]
    md += [f"| {x['changed_per_150']} | {x['true_net_per_150']:+d} | {x['upgrade']:.1%} | "
           f"{x['regression']:.1%} |" for x in r["power"]]
    md += ["", "升级规则换更大的题集（平均每 150 题翻转 12 题，两个门槛按比例放大）：", "",
           "| 题数 | 门槛（净胜/丢失） | 真实净增 0 | +5/150 | +10/150 |",
           "| --- | --- | --- | --- | --- |"]
    md += [f"| {x['tasks']} | ≥{x['min_net']} / ≤{x['max_lost']} | {x['net_0']:.1%} | "
           f"{x['net_5']:.1%} | {x['net_10']:.1%} |" for x in r["by_size"]]
    return "\n".join(md) + "\n"


def build() -> dict[str, Any]:
    d = decisions()
    share = sum(x["lost_answerable"] for x in d) / sum(x["losses"] for x in d)
    return {"decisions": d, "reruns": reruns(), "share_y": round(share, 4),
            "power": power(share), "by_size": by_size(share)}


def main() -> None:
    report = build()
    (RESULTS / "gate_history.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    text = markdown(report)
    (RESULTS / "gate_history.md").write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
