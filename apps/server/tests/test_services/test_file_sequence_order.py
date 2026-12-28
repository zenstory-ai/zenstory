import pytest

from services.file_tree_rules import place_sequence_number, resolve_new_file_order
from utils.title_sequence import MAX_FILE_ORDER


class _ScalarResult:
    def __init__(self, value):
        self.value = value

    def one(self):
        return self.value

    def all(self):
        return []


class _OrderSession:
    def __init__(self, max_order=None):
        self.max_order = max_order
        self.queries = 0

    def exec(self, _statement):
        self.queries += 1
        return _ScalarResult(self.max_order)


@pytest.mark.unit
@pytest.mark.parametrize("requested_order", [-7, 12, 580])
def test_nonzero_requested_order_wins_all_inferred_sequences(requested_order):
    session = _OrderSession(max_order=100)

    resolved = resolve_new_file_order(
        session,
        "project-1",
        "folder-1",
        title="第58章 第一节课",
        metadata={"chapter_number": 99},
        file_type="draft",
        requested_order=requested_order,
    )

    assert resolved == requested_order
    assert session.queries == 0


@pytest.mark.unit
def test_zero_order_uses_compatible_metadata_before_leading_title():
    session = _OrderSession(max_order=100)

    resolved = resolve_new_file_order(
        session,
        "project-1",
        "folder-1",
        title="第58章 第一节课",
        metadata={"chapter_number": 99, "episode_number": 77},
        file_type="draft",
        requested_order=0,
    )

    assert resolved == 99
    assert session.queries == 1


@pytest.mark.unit
def test_unset_order_uses_ordinary_append_when_no_sequence_exists():
    session = _OrderSession(max_order=8)

    resolved = resolve_new_file_order(
        session,
        "project-1",
        "folder-1",
        title="序章",
        metadata={"episode_number": 77},
        file_type="draft",
        requested_order=0,
    )

    assert resolved == 9
    assert session.queries == 1


def _displayed(number, order, siblings):
    """Sequence numbers in file-tree order: effective order, then sequence number."""
    rows = [*siblings, (order, number)]
    return [n for _, n in sorted(rows)]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("number", "siblings", "expected"),
    [
        pytest.param(5, [], 5, id="empty-folder"),
        pytest.param(5, [(1, 1), (2, 2), (4, 4)], 5, id="unshifted-append"),
        pytest.param(3, [(1, 1), (2, 2), (4, 4)], 3, id="unshifted-gap"),
        pytest.param(2, [(1, 1), (2, 2), (3, 3)], 2, id="unshifted-same-number"),
        pytest.param(52, [(1, 50), (2, 51)], 52, id="orders-below-numbers"),
        pytest.param(95, [(96, 92), (97, 93), (98, 94)], 99, id="shifted-append"),
        pytest.param(95, [(96, 92)], 99, id="shifted-append-leaves-room-for-skipped"),
        pytest.param(99, [(96, 92)], 103, id="shifted-number-above-the-last-order"),
        pytest.param(95, [(98, 94), (100, 96)], 99, id="shifted-recreated-chapter"),
        pytest.param(95, [(98, 94), (99, 95), (100, 96)], 99, id="shifted-same-number"),
        pytest.param(95, [(98, 94), (99, 95), (101, 95), (102, 96)], 101, id="after-duplicates"),
        pytest.param(12, [(20, 10), (22, 30)], 21, id="last-free-slot-before-the-next"),
        pytest.param(95, [(98, 94), (99, 96)], 99, id="no-free-slot"),
        pytest.param(95, [(99, 94), (99, 96)], 99, id="neighbours-share-an-order"),
        pytest.param(49, [(1, 50), (2, 51)], 1, id="before-the-first-number"),
        pytest.param(3, [(-4, 2), (1, 5)], 1, id="zero-is-not-a-position"),
        pytest.param(5, [(MAX_FILE_ORDER, 4)], MAX_FILE_ORDER, id="last-possible-order"),
    ],
)
def test_numbered_file_is_placed_between_its_numbered_siblings(number, siblings, expected):
    order = place_sequence_number(number, siblings)

    assert order == expected
    shown = _displayed(number, order, siblings)
    assert shown == sorted(shown)


@pytest.mark.unit
def test_manual_order_that_is_not_numeric_keeps_the_new_file_after_its_predecessor():
    # The author moved chapter 5 to the front; it is no upper bound for chapter 4.
    siblings = [(1, 5), (12, 1), (13, 2), (14, 3), (20, 6)]

    order = place_sequence_number(4, siblings)

    assert order == 15
    assert _displayed(4, order, siblings) == [5, 1, 2, 3, 4, 6]


@pytest.mark.unit
def test_sequence_number_beyond_the_order_range_is_still_rejected():
    with pytest.raises(ValueError):
        place_sequence_number(MAX_FILE_ORDER + 1, [(1, 1)])
