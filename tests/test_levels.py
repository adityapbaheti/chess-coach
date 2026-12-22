from coach import levels


def test_stage_boundaries():
    assert levels.stage_for(700)["n"] == 1
    assert levels.stage_for(800)["n"] == 2
    assert levels.stage_for(1199)["n"] == 2
    assert levels.stage_for(1500)["n"] == 4
    assert levels.stage_for(2500)["n"] == 6
    assert levels.stage_for(None)["n"] == 2   # unknown rating → treated as 800


def test_ratio_is_smoothed_for_rare_tags():
    assert levels.ratio(0.0, 0.0) == 1.0
    assert levels.ratio(0.05, 0.0) < 1.5          # a tag seen once doesn't explode against zero
    assert levels.ratio(2.0, 1.0) > 1.25          # a real 2x gap still reads as behind
    assert levels.ratio(1.0, None) == 1.0
