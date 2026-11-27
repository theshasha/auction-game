"""compare 命令的输出；合成对局见 tests/support/analyze_runs.py，计算口径见 tests/reporting/test_compare.py。"""

import pytest

from auction_game.cli.compare import main, report
from tests.support.analyze_runs import PROMPTS, compare_roster, execution_model, make_matches, write_matches

MODELS = ["m1", "m2", "m3", "m4", "m5", "m6"]


def section(output, title):
    return output.split(f"\n{title}\n", 1)[1].split("\n\n", 1)[0].splitlines()


def write_run(path, *, players=None, **options):
    write_matches(path, make_matches(), players=players or compare_roster(MODELS), **options)
    return path


def test_two_runs_print_columns_and_totals(tmp_path, capsys):
    personas_off = {**PROMPTS, "enable_personas": False}
    report([write_run(tmp_path / "a"), write_run(tmp_path / "b", prompts=personas_off)])
    output = capsys.readouterr().out
    assert section(output, "各场设置") == [
        "| 项目 | a | b |",
        "| --- | --- | --- |",
        "| 正赛局数（已结束/应打） | 2/5 | 2/5 |",
        "| 加赛局数 | 0 | 0 |",
        "| 人设开关 | 开 | 关 |",
    ]
    scores = section(output, "得分和名次")
    assert scores[0] == "| 模型 | a | b | 每局平均 | 95% 区间 | 局数 |"
    assert scores[2] == "| m2（乙） | 2.00（第 1 名） | 2.00（第 1 名） | 2.00 | 1.00 到 3.00 | 4（2 场） |"
    assert ("| m2 比 m5 | 1.50 | 0.00 到 3.00 | 4 |"
            in section(output, "名次相邻的两个模型"))
    totals = section(output, "各模型合计")
    # 离线赛没有花费列。
    assert totals[0].endswith("| 局末平均余额 |")
    assert totals[2].startswith("| m2 | 4 | 4 | 4 | 2/2（100%） |")
    whole = section(output, "全场")
    assert whole[0] == "| 指标 | a | b | 合计 |"
    assert "| 流局天数 | 0/4（0%） | 0/4（0%） | 0/8（0%） |" in whole


def test_same_settings_are_noted(tmp_path, capsys):
    report([write_run(tmp_path / "a")])
    output = capsys.readouterr().out
    assert "比赛参数、提示开关和各模型的名字、人设、渠道各场相同" in output
    assert "合计 |" not in section(output, "全场")[0]


def test_persona_versions_and_unpriced_cost(tmp_path, capsys):
    second = compare_roster(MODELS)
    second[0]["persona_text"] = "改过的人设文字。"
    second[1]["execution_model"] = execution_model(
        model="m2", provider="hub", max_tokens=1000, model_settings={},
        capabilities={"reasoning_status": "default", "cost": None})
    report([write_run(tmp_path / "20261016_120000_ai", run_type="ai"),
            write_run(tmp_path / "20261016_130000_ai", run_type="ai", players=second)])
    output = capsys.readouterr().out
    assert "| m1 的人设 | 甲的人设（第 1 版） | 甲的人设（第 2 版） |" in section(output, "各场设置")
    totals = section(output, "各模型合计")
    assert totals[0].endswith("| 花费 |")
    assert totals[2].startswith("| m2 |") and totals[2].endswith("| $0（另有 1 场无单价） |")
    assert "| 花费 | $0 | $0（不含无单价的 m2） | $0（不含无单价的模型） |" in section(output, "全场")


def test_last_takes_latest_regular_runs(tmp_path, monkeypatch, capsys):
    logs = tmp_path / "logs"
    for stamp in ("120000", "130000", "140000"):
        write_run(logs / f"20261016_{stamp}_ai", run_type="ai")
    write_run(logs / "20261016_150000_offline")
    monkeypatch.setattr("sys.argv", ["compare", "--last", "2"])
    main()
    assert section(capsys.readouterr().out, "各场设置")[0] == "| 项目 | 20261016_130000_ai | 20261016_140000_ai |"

    monkeypatch.setattr("sys.argv", ["compare", "--last", "4"])
    with pytest.raises(SystemExit, match="只有 3 场"):
        main()


@pytest.mark.parametrize("argv", [["compare"], ["compare", "logs/a", "--last", "1"], ["compare", "--last", "0"]])
def test_cli_needs_either_dirs_or_last(monkeypatch, capsys, argv):
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
