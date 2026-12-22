"""The feed of a live shift: events a program posts when they happen, from any thread (ADR-0040)."""

import threading

import pytest

from spingi.feed import Arrival, EventFeed


def test_a_posted_event_waits_to_be_taken_once_in_order_of_arrival():
    feed = EventFeed()
    assert not feed.pending() and feed.take() == []
    feed.post("alarm", camera="cam_east", zone=2)
    feed.post("door_open")
    assert feed.pending()
    assert feed.take() == [Arrival("alarm", {"camera": "cam_east", "zone": 2}, None), Arrival("door_open", {}, None)]
    assert not feed.pending() and feed.take() == []


def test_an_event_takes_the_time_of_the_shift_that_listens_when_it_is_posted():
    feed = EventFeed()
    now = [12.5]
    feed.clock = lambda: now[0]
    feed.post("alarm")
    now[0] = 40.0  # the shift takes it in later, between two steps: its time stays the one it arrived at
    assert [arrival.at_s for arrival in feed.take()] == [12.5]


@pytest.mark.parametrize(
    ("name", "data", "problem"),
    [
        ("Alarm!", {}, "name"),
        ("alarm", {"camera": ["a", "b"]}, "data.camera"),
        ("alarm", {"Bad Key": 1}, "data"),
        ("alarm", {f"k{i}": i for i in range(17)}, "data"),
    ],
)
def test_an_event_a_site_could_not_hold_is_refused_to_whoever_posts_it(name, data, problem):
    feed = EventFeed()
    with pytest.raises(ValueError, match=f"not an event: {problem}"):
        feed.post(name, **data)
    assert not feed.pending()


def test_a_key_of_the_data_may_be_called_name():
    feed = EventFeed()
    feed.post("alarm", name="east")
    assert feed.take()[0].data == {"name": "east"}


def test_nothing_is_posted_after_the_feed_is_closed():
    feed = EventFeed()
    feed.post("alarm")
    feed.close()
    with pytest.raises(ValueError, match="the feed is closed"):
        feed.post("alarm")
    assert feed.closed and len(feed.take()) == 1  # what was posted before is still taken


def test_events_posted_from_several_threads_all_arrive():
    feed = EventFeed()

    def post_many(camera: str) -> None:
        for _ in range(200):
            feed.post("alarm", camera=camera)

    threads = [threading.Thread(target=post_many, args=(f"cam_{i}",)) for i in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    taken = feed.take()
    assert len(taken) == 1600
    assert {a.data["camera"] for a in taken} == {f"cam_{i}" for i in range(8)}


def test_json_lines_are_posted_and_the_end_of_the_stream_closes_the_feed():
    feed = EventFeed()
    lines = ['{"name": "alarm", "data": {"camera": "cam_east"}}\n', "\n", '  {"name": "door_open"}  \n']
    feed.read_lines(lines).join(timeout=5)
    assert feed.closed and feed.take_invalid() == []
    assert feed.take() == [Arrival("alarm", {"camera": "cam_east"}, None), Arrival("door_open", {}, None)]


def test_a_line_that_is_not_an_event_is_kept_with_its_reason_and_stops_nothing():
    feed = EventFeed()
    lines = [
        "not json\n",
        "[1, 2]\n",
        '{"name": "alarm", "at": 40}\n',
        '{"data": {"camera": "cam_east"}}\n',
        '{"name": "alarm", "data": {"camera": "' + "x" * 300 + '"}}\n',
        '{"name": "alarm"}\n',
    ]
    feed.read_lines(lines).join(timeout=5)
    assert [a.name for a in feed.take()] == ["alarm"]
    assert feed.pending()  # a wrong line alone is something to take: the shift records it
    invalid = feed.take_invalid()
    assert [problem.split(":")[0] for _, problem in invalid] == [
        "Expecting value",
        "a line is a JSON object with name and data",
        "at",
        "name",
        "data.camera",
    ]
    assert invalid[0][0] == "not json" and all(len(line) <= 200 for line, _ in invalid)
    assert not feed.pending() and feed.take_invalid() == []
