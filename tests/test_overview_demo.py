"""The sample data (overview_demo.py) builds the Home numbers end to end, the same way every time, without a real
person in it, and without writing anything."""
from datetime import datetime

import overview
import overview_demo
from schedule import UAE

NOW = datetime(2026, 9, 22, 12, 0, tzinfo=UAE)


def sample(queue=()):
    return overview_demo.sample_inputs(NOW, 30, list(queue), {}, lambda name: False, [])


def test_the_sample_goes_through_overview_build(queue_file):
    queue_file.write([])
    built = overview.build(sample([{"id": "tip-1", "type": "tip", "status": "pending", "topic": "Ejari"}]))
    assert built["has_posts"] and built["kpis"]
    assert queue_file.read() == []                            # nothing was written


def test_the_sample_is_the_same_every_time_and_has_no_real_phone_numbers():
    first, second = sample(), sample()
    assert first == second
    assert first.log_rows and first.leads and first.inbox
    assert all(not lead.get("phone") for lead in first.leads)
