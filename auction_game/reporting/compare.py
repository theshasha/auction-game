"""个人赛多场合计，口径见 docs/analyze.md 的"多场合计"；打印和命令行入口在 auction_game.cli.compare。

各场按实际下场的型号加推理档位对齐，名字和目录键可以变。名次取最后一局日志里的累计排名，含加赛；
其余各项只算正赛局，各场的局数才可比。单场统计复用 analyze 的计算，只是传入正赛局。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from auction_game.reporting.analyze import (Mean, Ratio, bootstrap_interval, collect_player_stats, collect_run_stats,
                                            collect_usage, differing_settings, load_match_logs, played_runs)
from auction_game.reporting.run_output import model_label
from auction_game.reporting.run_paths import OFFLINE_RUN_TYPES, RunPaths

COMPARED_RUN_TYPES = ("ai", "offline")

ModelKey = tuple[str, str]   # (实际下场的型号, 推理档位)


@dataclass(frozen=True)
class Seat:
    """一场里一个模型的席位。"""

    name: str
    persona: tuple[str, str]    # (人设标题, 人设文字)
    channel: str                # 服务商、协议、输出上限和模型设置
    priced: bool


@dataclass(frozen=True)
class CompareRun:
    name: str
    offline: bool
    game: dict                  # 场次快照的 game 段
    prompts: dict
    seats: dict[ModelKey, Seat]
    regular: list[dict]         # 已结束的正赛局
    playoff_count: int
    ranks: dict[ModelKey, int]
    player_stats: dict          # analyze.collect_player_stats，只含正赛局
    run_stats: dict             # analyze.collect_run_stats，只含正赛局
    costs: dict[ModelKey, float] | None   # 整场花费，含加赛和发言；离线赛为 None


def _channel(execution: dict) -> str:
    parts = [f"{execution['provider']} / {execution['protocol']}", f"输出上限 {execution['max_tokens']}"]
    parts += [f"{key}={value}" for key, value in execution["model_settings"].items()]
    return "，".join(parts)


def load_compare_run(run_dir: Path) -> CompareRun:
    """读一场常规或离线个人赛；类型不对、或同一型号同一档位占了几席时报 ValueError。"""
    config = RunPaths(run_dir).read_config()
    if config["run_type"] not in COMPARED_RUN_TYPES:
        raise ValueError(f"{run_dir.name} 不是常规个人赛或离线个人赛，多场合计只收这两种")
    seats: dict[ModelKey, Seat] = {}
    key_of: dict[str, ModelKey] = {}
    for pc in config["players"]:
        execution = pc["execution_model"]
        capabilities = execution["capabilities"]
        key = (execution["model"], capabilities["reasoning_status"])
        if key in seats:
            raise ValueError(f"{run_dir.name} 里 {model_label(*key)} 占了不止一席，按模型对齐时分不开")
        seats[key] = Seat(pc["name"], (pc["persona_title"], pc["persona_text"]), _channel(execution),
                          capabilities.get("cost") is not None)
        key_of[pc["name"]] = key
    matches = load_match_logs(run_dir)
    regular = [payload for payload in matches if not payload["match"]["is_playoff"]]
    player_stats = collect_player_stats(regular)
    offline = config["run_type"] in OFFLINE_RUN_TYPES
    costs = None
    if not offline:
        usage = collect_usage(run_dir, config["players"])["players"]
        costs = {key_of[name]: totals["cost"] for name, totals in usage.items()}
    return CompareRun(
        name=run_dir.name, offline=offline, game=config["game"], prompts=config["prompts"], seats=seats,
        regular=regular, playoff_count=len(matches) - len(regular),
        ranks={key_of[entry["player"]]: entry["rank"] for entry in matches[-1]["standings_after_match"]},
        player_stats=player_stats, run_stats=collect_run_stats(regular, player_stats), costs=costs)


def latest_runs(count: int) -> list[Path]:
    """logs/ 下最新的 count 场至少打完一局的常规个人赛，从旧到新；不够时报 ValueError。"""
    runs = played_runs(("ai",))
    if len(runs) < count:
        raise ValueError(f"logs/ 下只有 {len(runs)} 场至少打完一局的常规个人赛，不够 {count} 场")
    return runs[-count:]


def _match_scores(run: CompareRun) -> list[dict[ModelKey, int]]:
    """各正赛局里每个模型的得分。"""
    key_of = {seat.name: key for key, seat in run.seats.items()}
    return [{key_of[name]: score for name, score in payload["match"]["scores"].items()} for payload in run.regular]


def _interval(samples: list[int]) -> tuple[float, float]:
    low, high = bootstrap_interval(samples)
    return low / len(samples), high / len(samples)


def _model_total(rows: list[dict], costs: list[float | None]) -> dict:
    """一个模型参加的各场 analyze 玩家行相加。costs 是它参加的真实场次的花费，没有单价的场次为 None，离线赛不在里面。"""
    def total(field):
        return sum(row[field] for row in rows)
    end_coins = [coins for row in rows for coins in row["end_coins"]]
    priced = [cost for cost in costs if cost is not None]
    return {
        "auction_score": total("auction_score"),
        "hit_score": total("super_score"),
        "days_won": total("days_won"),
        "super_hits": Ratio(total("super_hits"), total("super_uses")),
        "super_net_coins": total("super_net_coins"),
        "collision_burn": total("collision_burn"),
        "avg_bid": Mean(total("bid_sum"), total("bid_count")),
        "zero_bids": total("zero_bids"),
        "end_coins": Mean(sum(end_coins), len(end_coins)),
        "cost": sum(priced) if priced else None,
        "unpriced_runs": len(costs) - len(priced),
    }


def _settings_rows(runs: list[CompareRun], models: list[ModelKey]) -> list[tuple[str, list]]:
    """各场不同的设置：(项目, 各场的值)。按模型的项目只比它参加的场次，没参加的值为 None。"""
    # 正赛局数在各场设置的第一行已经有了。
    rows = [(key, values) for key, values in differing_settings([run.game for run in runs]).items()
            if key != "regular_matches"]
    for flag in runs[0].prompts:
        values = [run.prompts[flag] for run in runs]
        if len(set(values)) > 1:
            rows.append((flag, values))
    for key in models:
        seats = [run.seats.get(key) for run in runs]
        present = [seat for seat in seats if seat is not None]
        for field in ("name", "persona", "channel"):
            if len({getattr(seat, field) for seat in present}) > 1:
                rows.append(((key, field), [getattr(seat, field) if seat else None for seat in seats]))
    return rows


def compare_runs(runs: list[CompareRun]) -> dict:
    """多场合计。模型按全部正赛局的每局平均分从高到低排。"""
    keys = list(dict.fromkeys(key for run in runs for key in run.seats))
    samples: dict[ModelKey, list[int]] = {key: [] for key in keys}
    per_run_scores: list[list[dict[ModelKey, int]]] = [_match_scores(run) for run in runs]
    for matches in per_run_scores:
        for scores in matches:
            for key, score in scores.items():
                samples[key].append(score)
    models = sorted(keys, key=lambda key: (-sum(samples[key]) / len(samples[key]), model_label(*key)))

    scores = []
    for key in models:
        cells = []
        for run, matches in zip(runs, per_run_scores):
            if key not in run.seats:
                cells.append(None)
                continue
            cells.append((Mean(sum(match[key] for match in matches), len(matches)), run.ranks[key]))
        scores.append({"key": key, "label": model_label(*key),
                       "names": list(dict.fromkeys(run.seats[key].name for run in runs if key in run.seats)),
                       "cells": cells, "mean": Mean(sum(samples[key]), len(samples[key])),
                       "interval": _interval(samples[key]), "runs": sum(cell is not None for cell in cells)})

    # 名次相邻的两个模型，只比两人都参加的局，按同一局里的分差重抽样。
    pairs = []
    for upper, lower in zip(models, models[1:]):
        diffs = [match[upper] - match[lower] for matches in per_run_scores for match in matches
                 if upper in match and lower in match]
        pairs.append({"upper": model_label(*upper), "lower": model_label(*lower),
                      "diff": Mean(sum(diffs), len(diffs)), "interval": _interval(diffs) if diffs else None})

    totals = []
    for key in models:
        rows, costs = [], []
        for run in runs:
            if key not in run.seats:
                continue
            seat = run.seats[key]
            rows.append(next(row for row in run.player_stats["rows"] if row["name"] == seat.name))
            if run.costs is not None:
                costs.append(run.costs[key] if seat.priced else None)
        totals.append({"label": model_label(*key), **_model_total(rows, costs)})

    run_rows = []
    for run in runs:
        stats, players = run.run_stats, run.player_stats
        winning = stats["winning_bids"]
        unpriced = [model_label(*key) for key, seat in run.seats.items() if not seat.priced]
        run_rows.append({
            "collision_burn": stats["collision_burn"],
            "super_hits": Ratio(stats["super_hits"], stats["super_uses"]),
            "super_net_coins": stats["super_bounty_minted"] - stats["super_cost_spent"],
            "changed_days": Ratio(players["super_changed_days"], stats["total_days"]),
            "void_days": Ratio(stats["void_days"], stats["total_days"]),
            "winning_bid": Mean(sum(winning), len(winning)),
            "cap_wins": Ratio(stats["cap_wins"], len(winning)),
            "cost": None if run.costs is None else sum(cost for key, cost in run.costs.items()
                                                       if run.seats[key].priced),
            "unpriced": unpriced if run.costs is not None else [],
        })

    return {"models": models, "scores": scores, "pairs": pairs, "totals": totals, "run_rows": run_rows,
            "settings": _settings_rows(runs, models),
            "matches": [(len(run.regular), run.game["regular_matches"], run.playoff_count) for run in runs]}
