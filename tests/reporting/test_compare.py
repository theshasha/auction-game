"""多场合计的对齐和口径；合成对局见 tests/support/analyze_runs.py，打印见 tests/cli/test_compare_output.py。

make_matches 两局的得分：第 1 局乙 3、己 1，第 2 局乙 1、戊 1，其余 0。
"""

import json
from dataclasses import replace

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart
from pydantic_ai.usage import RequestUsage

from auction_game.agent.tasks import SpeechOutput
from auction_game.llm.execution import ExecutionResult
from auction_game.reporting.analyze import Mean, Ratio
from auction_game.reporting.compare import compare_runs, load_compare_run
from auction_game.reporting.run_paths import RunPaths
from tests.support.analyze_runs import (ANALYZE_GAME, PROMPTS, compare_roster, execution_model, make_matches,
                                        player_log, write_matches)
from tests.support.factories import NAMES, make_day, make_log

MODELS = ["m1", "m2", "m3", "m4", "m5", "m6"]


def renamed(payloads, mapping):
    text = json.dumps(payloads, ensure_ascii=False)
    for old, new in mapping.items():
        text = text.replace(f'"{old}"', f'"{new}"')
    return json.loads(text)


def playoff_match():
    """甲以 5 独占最高价获胜的一局加赛。"""
    day = make_day(1, [5, 4, 3, 2, 1, 0], game=ANALYZE_GAME)
    return {"match": make_log(match_index=3, is_playoff=True, days=[day], game=ANALYZE_GAME).to_dict()}


def run(path, matches=None, models=MODELS, **options):
    players = options.pop("players", None) or compare_roster(models)
    write_matches(path, matches or make_matches(), players=players, **options)
    return load_compare_run(path)


def by_label(rows):
    return {row["label"]: row for row in rows}


def test_runs_align_by_model_and_count_regular_matches_only(tmp_path):
    letters = dict(zip(NAMES, "ABCDEF"))
    first = run(tmp_path / "a")
    second = run(tmp_path / "b", renamed(make_matches() + [playoff_match()], letters),
                 players=compare_roster(MODELS, names=list(letters.values())))
    result = compare_runs([first, second])

    scores = by_label(result["scores"])
    assert result["scores"][0]["label"] == "m2"
    assert scores["m2"]["cells"] == [(Mean(4, 2), 1), (Mean(4, 2), 1)]
    assert scores["m2"]["mean"] == Mean(8, 4)
    assert scores["m2"]["names"] == ["乙", "B"]
    # 加赛甲得 1 分，只进名次，不进每局平均。
    assert scores["m1"]["cells"][1] == (Mean(0, 2), 2)
    assert result["matches"] == [(2, ANALYZE_GAME.regular_matches, 0), (2, ANALYZE_GAME.regular_matches, 1)]

    totals = by_label(result["totals"])
    assert totals["m2"]["days_won"] == 4
    assert totals["m2"]["super_hits"] == Ratio(2, 2)
    assert totals["m3"]["super_hits"] == Ratio(0, 2)
    assert totals["m1"]["days_won"] == 0
    # 全场表也只算两局正赛的 4 天，不含加赛那一天。
    assert result["run_rows"][1]["void_days"] == Ratio(0, 4)
    assert (("m1", "default"), "name") in dict(result["settings"])


def test_totals_pool_numerators_and_denominators(tmp_path):
    # 第二场多一局正赛：乙狙 6 落空，甲以 5 获胜。乙两场合计 2/3，不是两场命中率的平均 75%。
    day = make_day(1, [5, 4, 3, 2, 1, 0], super_bids={"乙": 6}, game=ANALYZE_GAME)
    extra = {"match": make_log(match_index=3, days=[day], game=ANALYZE_GAME).to_dict()}
    result = compare_runs([run(tmp_path / "a"), run(tmp_path / "b", make_matches() + [extra])])
    assert by_label(result["totals"])["m2"]["super_hits"] == Ratio(2, 3)
    assert by_label(result["scores"])["m1"]["mean"] == Mean(1, 5)


def test_reasoning_effort_splits_a_model(tmp_path):
    players = compare_roster(MODELS)
    players[1]["execution_model"] = execution_model(
        model="m1", provider="hub", max_tokens=1000, model_settings={},
        capabilities={"reasoning_status": "high", "cost": None})
    result = compare_runs([run(tmp_path, players=players)])
    assert {"m1", "m1 · high"} <= set(by_label(result["scores"]))


@pytest.mark.parametrize("options, message", [
    ({"models": ["m1"] * 6}, "m1 占了不止一席"),
    ({"run_type": "ai-test"}, "不是常规个人赛或离线个人赛"),
    ({"run_type": "team-offline", "team_of": {name: "红队" if index < 3 else "蓝队"
                                              for index, name in enumerate(NAMES)}}, "不是常规个人赛或离线个人赛"),
])
def test_rejects_runs_that_cannot_be_aligned(tmp_path, options, message):
    with pytest.raises(ValueError, match=message):
        run(tmp_path, **options)


def test_absent_model_leaves_a_gap(tmp_path):
    result = compare_runs([run(tmp_path / "a"), run(tmp_path / "b", models=MODELS[:5] + ["m7"])])
    scores = by_label(result["scores"])
    assert scores["m6"]["cells"][1] is None and scores["m6"]["runs"] == 1
    assert scores["m7"]["cells"][0] is None and scores["m7"]["mean"] == Mean(1, 2)
    # m6 和 m7 平均分相同、排在相邻两名，但没有共同的局。
    pair = next(pair for pair in result["pairs"] if (pair["upper"], pair["lower"]) == ("m6", "m7"))
    assert pair["diff"] == Mean(0, 0) and pair["interval"] is None


def test_paired_difference_interval_comes_from_same_match_differences(tmp_path):
    result = compare_runs([run(tmp_path)])
    pair = result["pairs"][0]
    # 乙 3、1 分，戊 0、1 分：同一局的分差是 3 和 0，两个样本重抽样的均值只有 0、1.5、3 三种。
    assert (pair["upper"], pair["lower"]) == ("m2", "m5")
    assert pair["diff"] == Mean(3, 2) and pair["interval"] == (0, 3)


def test_settings_list_only_what_differs(tmp_path):
    second_players = compare_roster(MODELS)
    second_players[0]["persona_text"] = "改过的人设文字。"
    second_players[1]["execution_model"] = execution_model(model="m2", provider="other", max_tokens=1000,
                                                           model_settings={"effort": "low"})
    first = run(tmp_path / "a")
    second_matches = make_matches()
    for payload in second_matches:
        payload["match"]["game"] = replace(ANALYZE_GAME, max_bid=9, regular_matches=4).to_dict()
    second = run(tmp_path / "b", second_matches, players=second_players,
                 prompts={**PROMPTS, "enable_personas": False})
    result = compare_runs([first, second])
    settings = dict(result["settings"])
    # 正赛局数只在局数那一行里，不重复列。
    assert result["matches"][1] == (2, 4, 0)
    assert settings["max_bid"] == [ANALYZE_GAME.max_bid, 9]
    assert settings["enable_personas"] == [True, False]
    assert settings[(("m1", "default"), "persona")] == [("甲的人设", "你是甲。"), ("甲的人设", "改过的人设文字。")]
    assert settings[(("m2", "default"), "channel")] == ["hub / chat，输出上限 1000",
                                                         "other / chat，输出上限 1000，effort=low"]
    assert len(settings) == 4


def reply_with_usage(run_dir, number):
    """给第 number 名玩家写一条输入 1000、输出 100 的回复，按合成单价花 $2。"""
    pc = RunPaths(run_dir).read_config()["players"][number - 1]
    reply = ModelResponse(parts=[TextPart("回复")], usage=RequestUsage(input_tokens=1000, output_tokens=100))
    player_log(run_dir, pc).success(
        {"title": "开局发言", "task": "speech", "context": "开局发言"},
        ExecutionResult(SpeechOutput("策略", "发言", []), [ModelRequest(parts=[UserPromptPart("请发言")]), reply], []))


def test_costs_add_up_by_model_and_unpriced_is_not_zero(tmp_path):
    players = compare_roster(MODELS)
    players[0]["execution_model"] = execution_model(
        model="m1", provider="hub", max_tokens=1000, model_settings={},
        capabilities={"reasoning_status": "default", "cost": None})
    runs = []
    for stamp in ("120000", "130000"):
        run_dir = tmp_path / f"20261016_{stamp}_ai"
        write_matches(run_dir, make_matches(), players=players, run_type="ai")
        reply_with_usage(run_dir, 1)
        reply_with_usage(run_dir, 2)
        runs.append(load_compare_run(run_dir))
    result = compare_runs(runs)
    totals = by_label(result["totals"])
    assert totals["m1"]["cost"] is None and totals["m1"]["unpriced_runs"] == 2
    assert totals["m2"]["cost"] == pytest.approx(4) and totals["m2"]["unpriced_runs"] == 0
    assert result["run_rows"][0]["cost"] == pytest.approx(2)
    assert result["run_rows"][0]["unpriced"] == ["m1"]


def test_offline_runs_have_no_cost(tmp_path):
    result = compare_runs([run(tmp_path)])
    assert result["run_rows"][0]["cost"] is None
    assert by_label(result["totals"])["m1"]["cost"] is None
    assert by_label(result["totals"])["m1"]["unpriced_runs"] == 0
