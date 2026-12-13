"""对局回放：拿假模型赛的请求原文核对页面里每人每轮收到的信、当前金币和累计得分。"""

import json
import re
import shutil
import sys

import pytest

from auction_game.agent.log import read_records
from auction_game.cli import replay as replay_command
from auction_game.cli.offline_demo import generate_demo
from auction_game.reporting.replay import build_replay, render_replay, round_records
from auction_game.reporting.run_paths import RunPaths
from tests.support.offline import configure_offline_demo


def request_text(entry):
    return [part["content"] for part in entry["messages"][0]["parts"] if part["part_kind"] == "user-prompt"][-1]


def reply_text(entry):
    return "".join(part["content"] for message in entry["messages"] if message["kind"] == "response"
                   for part in message["parts"] if part["part_kind"] == "text")


def check_against_requests(run_dir, data):
    """页面数据和每条请求原文、模型回复一致；返回页面里收到的信的总数。"""
    paths = RunPaths(run_dir)
    players = paths.read_config()["players"]
    names = [pc["name"] for pc in players]
    last = len(data["matches"]) if data["finished"] else None
    records = [round_records(paths, pc["number"], last) for pc in players]
    requests = [{where: request_text(entry) for where, entry in by_round.items()} for by_round in records]
    letters = 0
    for index, match in enumerate(data["matches"], 1):
        for key in match["cols"]:
            for i, entry in enumerate(match["rounds"][key]):
                # 策略、发言、记忆和总结都取自这一轮模型的回复，有这一段就进页面。
                reply = reply_text(records[i][(index, key)])
                for field in ("strategy", "speech"):
                    assert (f"<{field}>" in reply) == (field in entry), (names[i], index, key, field)
                for field in ("strategy", "speech", "memory", "sum"):
                    if field in entry:
                        assert entry[field].strip() and entry[field].strip() in reply, (names[i], index, key, field)
                if key == "mem":
                    assert set(entry) & {"memory", "sum"}, (names[i], index)
                prompt = requests[i][(index, key)]
                received = entry.get("in", [])
                letters += len(received)
                for sender, text in received:
                    assert f"【{names[sender]}】{text.strip()}" in prompt, (names[i], index, key)
                assert sorted(names[sender] for sender, _ in received) == letter_senders(prompt), (names[i], index, key)
        for number, day in enumerate(match["days"], 1):
            if number == 1:
                continue
            prompt = requests[0][(index, f"d{number}")]
            table = dict(re.findall(r"^\| (\S+) \|(?:.*\|)? (\d+) \|$", prompt, re.M))
            assert [int(table[name]) for name in names] == day["coins"], (index, number)
            line = re.search(r"^(?:全员)?累计总分：.*$", prompt, re.M)[0]
            assert [int(re.search(re.escape(name) + r" (\d+) 分", line)[1]) for name in names] == day["score"]
    return letters


def letter_senders(prompt):
    """请求原文里收到的信的写信人，排好序；信紧跟在标题后，每封一段，以【名字】开头。假模型的信只有一段。"""
    found = re.search(r"(?:写的信|写给你的私信)：\n\n(.*)", prompt, re.S)
    senders = []
    for paragraph in found[1].split("\n\n") if found else ():
        head = re.match(r"【(\S+?)】", paragraph)
        if not head:
            break
        senders.append(head[1])
    return sorted(senders)


def hide_markers(run_dir):
    """往快照写一个独特的渠道名、往一条成功记录塞一段 thinking，返回这两段文字。"""
    paths = RunPaths(run_dir)
    config = paths.read_config()
    for pc in config["players"]:
        pc["execution_model"]["provider"] = "渠道名不该出现"
    paths.config.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    log = paths.player(1)
    records, _ = read_records(log)
    records[1]["messages"][1]["parts"].insert(0, {"part_kind": "thinking", "content": "thinking 不该出现"})
    log.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    return ["渠道名不该出现", "thinking 不该出现"]


def assert_private_text_hidden(run_dir, page, markers):
    system_prompt = json.loads(RunPaths(run_dir).player(1).read_text(encoding="utf-8").splitlines()[0])["content"]
    assert "【你的身份】" in system_prompt
    for text in [*markers, "【你的身份】"]:
        assert text not in page


def test_personal_replay(tmp_path, monkeypatch, config_files, teams_file):
    configure_offline_demo(monkeypatch, config_files, teams_file)
    run_dir = tmp_path / "20261016_120000_ai"
    generate_demo(run_dir, test_model=True)
    markers = hide_markers(run_dir)
    data = build_replay(run_dir)

    assert check_against_requests(run_dir, data) > 0
    matches = data["matches"]
    assert [match["playoff"] for match in matches] == [False, False, False, True]
    assert matches[0]["cols"] == ["open", "d1", "d2", "d3", "sp", "mem"]
    assert all(match["cols"] == ["d1", "d2", "d3", "sp", "mem"] for match in matches[1:])
    assert matches[3]["note"].startswith("加赛：甲、乙并列第一，各 ")
    assert data["teams"] is None and [player["n"] for player in data["players"]] == ["甲", "乙", "丙", "丁"]
    assert all(player["persona"] for player in data["players"])
    # 最后一轮是观众总结，只有总结正文。
    assert all(set(entry) == {"sum"} for entry in matches[-1]["rounds"]["mem"])
    assert_private_text_hidden(run_dir, render_replay(data), markers)

    # 模型的文字里有 </script><!-- 时，页面内嵌的数据也完整。
    matches[0]["rounds"]["d1"][0]["strategy"] += "\n</script><!--<script>alert(1)</script>-->"
    assert embedded_data(render_replay(data)) == data

    # 命令不传目录时选最新的打完了的真实场次：更新的没打完的、离线赛都跳过。
    unfinished = shutil.copytree(run_dir, tmp_path / "20261017_120000_ai")
    paths = RunPaths(unfinished)
    speeches = paths.speeches.read_text(encoding="utf-8")
    paths.speeches.write_text(speeches[:speeches.index("===== 观众总结")], encoding="utf-8")
    shutil.copytree(run_dir, tmp_path / "20261018_120000_offline")
    monkeypatch.setattr("auction_game.reporting.run_paths.LOG_DIR", tmp_path)
    monkeypatch.setattr(sys, "argv", ["replay"])
    replay_command.main()
    assert (run_dir / "replay.html").exists()
    assert not (unfinished / "replay.html").exists()
    # 观众总结还没写进公开发言就停下的场次：最终感言和观众总结的任务记录都在，但不算进最后一局。
    partial = build_replay(unfinished)
    assert not partial["finished"] and len(partial["matches"]) == 4
    assert partial["matches"][-1]["cols"] == ["d1", "d2", "d3"]
    assert data["finished"]


def cut_player_logs(run_dir, keep):
    """把每名玩家的任务日志截到 keep(编号, 标题) 为假的第一条记录之前，模拟比赛停在这里。"""
    paths = RunPaths(run_dir)
    for pc in paths.read_config()["players"]:
        log = paths.player(pc["number"])
        records, _ = read_records(log)
        end = next((k for k, entry in enumerate(records[1:], 1) if not keep(pc["number"], entry["title"])),
                   len(records))
        log.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records[:end]),
                       encoding="utf-8")


def test_unfinished_replay(tmp_path, monkeypatch, capsys, config_files, teams_file):
    configure_offline_demo(monkeypatch, config_files, teams_file)
    run_dir = tmp_path / "20261016_120000_ai"
    generate_demo(run_dir, test_model=True)
    paths = RunPaths(run_dir)
    # 停在第 2 局整理记忆：局末发言全员交了，记忆只有 1 号交了；第 2 局的局日志已存下。
    cut_player_logs(run_dir, lambda number, title: not (
        title == "第 2 局累计私有记忆" and number != 1 or title == "第 3 局策略规划（含首日出价）"))
    for index in (3, 4):
        paths.match(index).unlink()
    speeches = paths.speeches.read_text(encoding="utf-8")
    paths.speeches.write_text(speeches[:speeches.index("===== 第 3 局")], encoding="utf-8")

    data = build_replay(run_dir)
    assert not data["finished"]
    assert [match["cols"] for match in data["matches"]] == [["open", "d1", "d2", "d3", "sp", "mem"],
                                                            ["d1", "d2", "d3", "sp"]]
    assert all(len(scores) == 2 for scores in data["scores"])
    assert check_against_requests(run_dir, data) > 0

    monkeypatch.setattr(sys, "argv", ["replay", str(run_dir)])
    replay_command.main()
    assert "只含前 2 局" in capsys.readouterr().out
    assert embedded_data((run_dir / "replay.html").read_text(encoding="utf-8")) == data

    # 一局都没打完：没有可回放的内容。
    for index in (1, 2):
        paths.match(index).unlink()
    with pytest.raises(ValueError, match="没有可回放的内容"):
        build_replay(run_dir)


def embedded_data(page):
    """页面里内嵌的数据：从数据标签开始，到它后面的第一个 </script> 为止，和浏览器取的范围一样。"""
    start = page.index('<script id="data" type="application/json">') + len('<script id="data" type="application/json">')
    return json.loads(page[start:page.index("</script>", start)])


def test_replay_without_personas_has_no_persona(tmp_path, monkeypatch, config_files, teams_file):
    config, configs = configure_offline_demo(monkeypatch, config_files, teams_file)
    config["prompts"]["enable_personas"] = False
    run_dir = tmp_path / "20261016_120000_offline"
    generate_demo(run_dir, test_model=True)
    data = build_replay(run_dir)
    assert all("persona" not in player for player in data["players"])
    page = render_replay(data)
    assert all(pc.profile.persona_title not in page for pc in configs)


def test_team_replay(tmp_path, monkeypatch, config_files, teams_file):
    configure_offline_demo(monkeypatch, config_files, teams_file, team=True)
    run_dir = tmp_path / "20261016_120000_team-offline"
    generate_demo(run_dir, test_model=True, team=True)
    markers = hide_markers(run_dir)
    data = build_replay(run_dir)

    assert check_against_requests(run_dir, data) > 0
    matches = data["matches"]
    assert data["teams"] == ["红队", "蓝队"] and [player["t"] for player in data["players"]] == [0, 0, 0, 1, 1, 1]
    assert matches[0]["cols"] == ["open", "t1", "t2", "t3", "d1", "d2", "d3", "sp", "mem"]
    assert all(match["cols"] == ["t1", "t2", "t3", "d1", "d2", "d3", "sp", "mem"] for match in matches[1:])
    assert matches[-1]["playoff"] and re.fullmatch(r"加赛：两队各 \d+ 分", matches[-1]["note"])
    assert_private_text_hidden(run_dir, render_replay(data), markers)


def test_replay_refuses_non_run_directory(tmp_path):
    with pytest.raises(ValueError, match="不是场次目录"):
        build_replay(tmp_path)
