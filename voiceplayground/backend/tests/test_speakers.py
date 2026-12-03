from app.metrics.speakers import speaker_metrics

REF = [{"speaker": "A", "start_ms": 0, "end_ms": 1000}, {"speaker": "B", "start_ms": 1200, "end_ms": 2000},
       {"speaker": "A", "start_ms": 2200, "end_ms": 3000}]


def test_perfect_with_renamed_labels():
    m = speaker_metrics([("Guest-2", 0, 1000), ("Guest-1", 1200, 2000), ("Guest-2", 2200, 3000)], REF)
    assert m["speakers_detected"] == 2 and m["speakers_reference"] == 2
    assert m["speaker_confusion"] == 0 and m["turns_correct"] == 3
    assert m["mapping"] == {"A": "Guest-2", "B": "Guest-1"}


def test_one_turn_misattributed():
    m = speaker_metrics([("1", 0, 1000), ("2", 1200, 2000), ("2", 2200, 3000)], REF)
    assert m["turns_correct"] == 2
    assert abs(m["speaker_confusion"] - 800 / 2600) < 1e-9


def test_no_ground_truth_and_unknown_labels():
    m = speaker_metrics([("Unknown", 0, 500), ("Guest-1", 0, 900), (None, 1, 2)])
    assert m == {"speakers_detected": 1, "labels": ["Guest-1"]}
    assert speaker_metrics([("Unknown", 0, 500)]) is None
