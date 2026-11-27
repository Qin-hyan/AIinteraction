"""Week 17 发布索引与迁移登记 — 单元测试。"""

from __future__ import annotations

import pytest

from .release_index import (
    EvidenceStatus,
    MigrationEntry,
    RegressionRecord,
    ReleaseIndex,
    build_index,
)


def mig(status=EvidenceStatus.NOT_VERIFIED, evidence="") -> MigrationEntry:
    return MigrationEntry(
        module="reminder_prefs",
        source_path="service/reminder_prefs.py",
        target_project="personal-wearable-demo",
        replaced_scenario="反馈场景：忽略→冷却改为个性化静音",
        explanation="输入：事件；状态：偏好版本；输出：是否提醒；失败：版本回退",
        status=status,
        evidence=evidence,
    )


def reg(ok=True) -> RegressionRecord:
    return RegressionRecord(
        command="pytest service/ -q",
        result="742 passed" if ok else "1 failed",
        executed_at="2026-11-28T01:10:00+08:00",
        passed=742,
        failed=0 if ok else 1,
    )


# ------------------------------------------------------------ 迁移登记


def test_migration_requires_module_and_path():
    with pytest.raises(ValueError, match="模块与源码路径"):
        MigrationEntry(
            module="", source_path="", target_project="x",
            replaced_scenario="s", explanation="e",
        )


def test_migration_requires_scenario():
    with pytest.raises(ValueError, match="场景"):
        MigrationEntry(
            module="m", source_path="p", target_project="x",
            replaced_scenario="  ", explanation="e",
        )


def test_migration_requires_explanation():
    with pytest.raises(ValueError, match="解释"):
        MigrationEntry(
            module="m", source_path="p", target_project="x",
            replaced_scenario="s", explanation="",
        )


def test_verified_migration_requires_evidence():
    with pytest.raises(ValueError, match="可核实证据"):
        mig(status=EvidenceStatus.VERIFIED, evidence="")


def test_verified_migration_with_evidence_ok():
    m = mig(status=EvidenceStatus.VERIFIED, evidence="screenshot + log 2026-11-28")
    assert m.status is EvidenceStatus.VERIFIED


# ------------------------------------------------------------ 回归记录


def test_regression_requires_command_and_time():
    with pytest.raises(ValueError, match="命令"):
        RegressionRecord(command="", result="x", executed_at="t")
    with pytest.raises(ValueError, match="执行时间"):
        RegressionRecord(command="c", result="x", executed_at="")


def test_regression_ok_flag():
    assert reg().ok is True
    assert reg(ok=False).ok is False


# ------------------------------------------------------------ 发布索引


def test_index_requires_version_and_time():
    with pytest.raises(ValueError, match="版本"):
        ReleaseIndex(version="", generated_at="t")
    with pytest.raises(ValueError, match="生成时间"):
        ReleaseIndex(version="v1", generated_at="")


def test_empty_index_is_not_release_ready():
    idx = build_index(
        version="w01-w18-rc1", generated_at="2026-11-28T01:10:00+08:00",
        branches={}, regressions=[], migrations=[],
    )
    assert idx.regression_ok is False
    assert "没有回归记录" in idx.blockers()[0]
    assert idx.to_dict()["release_ready"] is False


def test_index_with_failed_regression_blocked():
    idx = build_index(
        version="rc", generated_at="t", branches={},
        regressions=[reg(ok=False)], migrations=[mig(EvidenceStatus.VERIFIED, "ev")],
    )
    assert "存在失败的回归记录" in idx.blockers()


def test_index_without_verified_migration_blocked():
    idx = build_index(
        version="rc", generated_at="t", branches={},
        regressions=[reg()], migrations=[mig()],
    )
    assert "没有已验证的个人迁移" in idx.blockers()
    assert idx.to_dict()["verified_migrations"] == 0


def test_full_index_is_release_ready():
    idx = build_index(
        version="w01-w18-rc1",
        generated_at="2026-11-28T01:10:00+08:00",
        branches={"feature/week17-release": {"head": "abc123"}},
        regressions=[reg()],
        migrations=[mig(EvidenceStatus.VERIFIED, "evidence")],
        capabilities={"dbcnn": "near_edge_pc"},
    )
    assert idx.regression_ok is True
    assert idx.blockers() == []
    assert idx.to_dict()["release_ready"] is True


def test_unresolved_notes_appear_as_blockers():
    idx = build_index(
        version="rc", generated_at="t", branches={},
        regressions=[reg()], migrations=[mig(EvidenceStatus.VERIFIED, "ev")],
        unresolved=["第二轮任务测试未执行"],
    )
    assert "第二轮任务测试未执行" in idx.blockers()
    assert idx.to_dict()["release_ready"] is False


def test_empty_unresolved_note_rejected():
    idx = ReleaseIndex(version="v", generated_at="t")
    with pytest.raises(ValueError, match="未解决项"):
        idx.add_unresolved("  ")


def test_to_dict_is_json_safe():
    import json

    idx = build_index(
        version="rc", generated_at="t", branches={}, regressions=[reg()], migrations=[mig()]
    )
    assert "release_ready" in json.dumps(idx.to_dict(), ensure_ascii=False)