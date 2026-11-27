"""打印个人赛多场合计，口径见 docs/analyze.md 的"多场合计"。

用法：
    python -m auction_game.cli.compare logs/<目录名> [logs/<目录名> ...]
    python -m auction_game.cli.compare --last 3
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from auction_game.reporting.analyze import Mean, Ratio
from auction_game.reporting.compare import compare_runs, latest_runs, load_compare_run
from auction_game.reporting.cost import dollars
from auction_game.reporting.run_output import model_label

GAME_LABELS = {"daily_pool": "每天奖池", "regular_matches": "正赛局数", "initial_coins": "初始金币",
               "daily_salary": "工资", "max_bid": "出价上限", "super_cost": "超级出价成本",
               "super_bounty": "悬赏", "super_hit_score": "命中分"}
PROMPT_LABELS = {"enable_personas": "人设开关", "enable_predictions": "预测开关", "enable_writing_style": "写作要求开关"}
FIELD_LABELS = {"name": "名字", "persona": "人设", "channel": "渠道"}


def _print_table(title: str, header: list[str], lines: list[list[str]], notes: tuple[str, ...] = ()) -> None:
    print(title)
    print("| " + " | ".join(header) + " |")
    print("|" + " --- |" * len(header))
    for line in lines:
        print("| " + " | ".join(line) + " |")
    for note in notes:
        print(note)
    print()


def _ratio(value: Ratio) -> str:
    text = f"{value.part}/{value.whole}"
    return f"{text}（{value.part / value.whole:.0%}）" if value.whole else text


def _mean(value: Mean) -> str:
    return f"{value.value:.2f}" if value.value is not None else "—"


def _interval(interval: tuple[float, float] | None) -> str:
    return f"{interval[0]:.2f} 到 {interval[1]:.2f}" if interval is not None else "—"


def _persona_texts(values: list) -> list[str]:
    """人设写标题；同一标题有几种文字时，按出现顺序标第几版。"""
    versions: dict[str, list[str]] = {}
    for value in values:
        if value is not None and value[1] not in versions.setdefault(value[0], []):
            versions[value[0]].append(value[1])
    texts = []
    for value in values:
        if value is None:
            texts.append("—")
        elif len(versions[value[0]]) > 1:
            texts.append(f"{value[0]}（第 {versions[value[0]].index(value[1]) + 1} 版）")
        else:
            texts.append(value[0])
    return texts


def _settings_line(item, values: list) -> list[str]:
    if isinstance(item, tuple):
        key, field = item
        cells = (_persona_texts(values) if field == "persona"
                 else ["—" if value is None else value for value in values])
        return [f"{model_label(*key)} 的{FIELD_LABELS[field]}", *cells]
    if item in GAME_LABELS:
        return [GAME_LABELS[item], *("、".join(map(str, value)) if isinstance(value, list) else str(value)
                                     for value in values)]
    return [PROMPT_LABELS.get(item, item), *("开" if value else "关" for value in values)]


def _run_cost(row: dict) -> str:
    if row["cost"] is None:
        return "—"
    return dollars(row["cost"]) + (f"（不含无单价的 {'、'.join(row['unpriced'])}）" if row["unpriced"] else "")


def _model_cost(total: dict) -> str:
    if total["cost"] is None:
        return "无单价" if total["unpriced_runs"] else "—"
    return dollars(total["cost"]) + (f"（另有 {total['unpriced_runs']} 场无单价）" if total["unpriced_runs"] else "")


def report(run_dirs: list[Path]) -> None:
    runs = [load_compare_run(run_dir) for run_dir in run_dirs]
    result = compare_runs(runs)
    names = [run.name for run in runs]
    real = any(not run.offline for run in runs)
    print("个人赛多场合计：按实际下场的型号和推理档位对齐；除名次外只算正赛局；比率和平均值的合计是分子、分母各自相加")
    print()

    settings = [["正赛局数（已结束/应打）", *(f"{done}/{planned}" for done, planned, _ in result["matches"])],
                ["加赛局数", *(str(playoffs) for *_, playoffs in result["matches"])]]
    settings += [_settings_line(item, values) for item, values in result["settings"]]
    _print_table("各场设置", ["项目", *names], settings,
                 () if result["settings"] else ("比赛参数、提示开关和各模型的名字、人设、渠道各场相同",))

    score_lines = []
    for row in result["scores"]:
        cells = ["—" if cell is None else f"{_mean(cell[0])}（第 {cell[1]} 名）" for cell in row["cells"]]
        score_lines.append([f"{row['label']}（{'、'.join(row['names'])}）", *cells, _mean(row["mean"]),
                            _interval(row["interval"]), f"{row['mean'].count}（{row['runs']} 场）"])
    _print_table("得分和名次", ["模型", *names, "每局平均", "95% 区间", "局数"], score_lines,
                 ("各场一列是正赛的每局平均分，括号里是这场已打完各局后的名次（含加赛）。",
                  "区间按局有放回地重抽样；同一场前后几局有记忆延续，并不完全独立，所以区间偏窄。"))

    if result["pairs"]:
        _print_table("名次相邻的两个模型", ["对比", "每局平均分差", "95% 区间", "共同局数"],
                     [[f"{pair['upper']} 比 {pair['lower']}", _mean(pair["diff"]), _interval(pair["interval"]),
                       str(pair["diff"].count)] for pair in result["pairs"]],
                     ("只比两个模型都参加的局，按同一局里的分差重抽样；区间包含 0，就是这几场还分不出高下。",))

    header = ["模型", "拍卖分", "命中分", "赢下的天数", "超级出价命中", "超级出价净金币", "撞车损失（金币）",
              "平均正常出价（不含流局日）", "正常出价为零", "局末平均余额", *(["花费"] if real else [])]
    lines = [[total["label"], str(total["auction_score"]), str(total["hit_score"]), str(total["days_won"]),
              _ratio(total["super_hits"]), f"{total['super_net_coins']:+d}", str(total["collision_burn"]),
              _mean(total["avg_bid"]), str(total["zero_bids"]), _mean(total["end_coins"]),
              *([_model_cost(total)] if real else [])] for total in result["totals"]]
    _print_table("各模型合计", header, lines,
                 ("花费是整场的，含加赛和发言，按开赛时的单价计；失败、取消和强关时的请求没有用量记录，所以是下限。",)
                 if real else ())

    rows = result["run_rows"]
    with_total = len(runs) > 1

    def line(label, values, fmt, total=None):
        cells = [fmt(value) for value in values]
        if with_total:
            cells.append(total if total is not None else fmt(sum(values[1:], values[0])))
        return [label, *cells]

    run_lines = [
        line("撞车损失（金币）", [row["collision_burn"] for row in rows], str),
        line("超级出价命中", [row["super_hits"] for row in rows], _ratio),
        line("超级出价净金币", [row["super_net_coins"] for row in rows], lambda value: f"{value:+d}"),
        line("超级出价改变当日结果的天数", [row["changed_days"] for row in rows], _ratio),
        line("流局天数", [row["void_days"] for row in rows], _ratio),
        line("获胜价平均", [row["winning_bid"] for row in rows], _mean),
        line("出价上限获胜的天数", [row["cap_wins"] for row in rows], _ratio),
    ]
    if real:
        costs = [row["cost"] for row in rows if row["cost"] is not None]
        cost_cells = [_run_cost(row) for row in rows]
        unpriced = any(row["unpriced"] for row in rows)
        run_lines.append(["花费", *cost_cells, *([dollars(sum(costs)) + ("（不含无单价的模型）" if unpriced else "")]
                                               if with_total else [])])
    _print_table("全场", ["指标", *names, *(["合计"] if with_total else [])], run_lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="个人赛多场合计")
    parser.add_argument("run_dirs", nargs="*", type=Path, help="常规或离线个人赛的场次目录，可以传多个")
    parser.add_argument("--last", type=int, metavar="N", help="改用 logs/ 下最新的 N 场常规个人赛")
    args = parser.parse_args()
    if bool(args.run_dirs) == (args.last is not None):
        parser.error("传场次目录或 --last N，二选一")
    if args.last is not None and args.last < 1:
        parser.error("--last 至少是 1")
    try:
        report(args.run_dirs or latest_runs(args.last))
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
