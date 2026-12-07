import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bookfactory import lqe_profiles as profiles
from bookfactory import settings


@pytest.mark.parametrize(
    "mode,minimum,style,plot",
    [
        ("draft", 80, 75, 95),
        ("standard", 90, 85, 95),
        ("enhanced", 93, 88, 98),
        ("publication", 90, 85, 95),
        ("custom", 90, 85, 95),
    ],
)
def test_presets(mode, minimum, style, plot):
    policy = settings.Policy(lqe_mode=mode)
    assert policy.lqe_minimum == minimum
    assert (
        policy.lqe_thresholds["style"] == style
        and policy.lqe_thresholds["plot"] == plot
    )
    assert settings.Policy(lqe_mode=mode, lqe_minimum=97).lqe_minimum == 97


def test_profile_snapshot_and_legacy_compatibility():
    engine = create_engine("sqlite://")
    settings.ConfigRevision.__table__.create(engine)
    from bookfactory.batch_disclosure import BatchDisclosureTask, BatchDisclosureRelease
    BatchDisclosureTask.__table__.create(engine)
    BatchDisclosureRelease.__table__.create(engine)
    from bookfactory.specialist_source_guard import SpecialistSourceFence, SpecialistSourceFenceRelease
    SpecialistSourceFence.__table__.create(engine)
    SpecialistSourceFenceRelease.__table__.create(engine)
    with Session(engine) as db:
        settings.save(db, "policies", {"repair_rounds": 1, "lqe_minimum": 88})
        before = settings.snapshot(db)
        assert before["policies"]["values"]["lqe_minimum"] == 88
        assert profiles.policy_instructions("quality", before) == ""
        values = settings.policies(db)["values"]
        assert len(values["lqe_age_rules"]) == 7
        values.update(
            lqe_mode="custom",
            lqe_audience="4–6",
            lqe_devices="Рефрен",
            lqe_rules="Сохрани паузы",
            lqe_cliches="И вот",
        )
        values["lqe_age_rules"]["4–6"] = "Без погонь"
        settings.set_policies(settings.Policy(**values), db)
        after = settings.snapshot(db)
        for role in (
            "quality",
            "chapter",
            "editor",
            "regression_previous",
            "regression_original",
        ):
            instructions = profiles.policy_instructions(role, after)
            assert all(
                x in instructions
                for x in ("Рефрен", "Сохрани паузы", "И вот", "Без погонь")
            )
            assert "16–17" not in instructions
        assert not profiles.policy_instructions("extractor", after)
        settings.set_policies(settings.Policy(repair_rounds=1), db)
        assert settings.policies(db)["values"]["lqe_rules"] == "Сохрани паузы"
        assert profiles.policy_instructions("quality", before) == ""


@pytest.mark.parametrize(
    "options",
    [
        {"lqe_age_rules": {}},
        {"lqe_audience": "99"},
        {"lqe_mode": "missing"},
        {"lqe_rules": "x" * 8001},
    ],
)
def test_invalid_profile(options):
    with pytest.raises(ValueError):
        settings.Policy(**options)
