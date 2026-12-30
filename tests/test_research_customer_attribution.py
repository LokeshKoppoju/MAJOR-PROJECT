"""Regression: a conflict/replan retry must keep the booking bound to its customer."""
from research.architectures import Adaptive
from research.run import book, make_request
from research.scenarios import SCENARIOS
from research.world import World
from modules.network.Parking_Management_System_NETWORK_TRANSPORT.app.models import Reservation


def test_adaptive_booking_replan_retry_preserves_customer_ownership():
    _, spec, request_spec, _, options = SCENARIOS['S08']
    world = World(spec, hooks=options.get('hooks'))
    customer_id = 'research-customer-17'
    try:
        request = make_request(world, request_spec)
        system = Adaptive(world, request)
        outcome, committed = book(world, system, customer_id)
        assert committed is not None, outcome
        proposal, record = committed
        assert proposal['user'] == customer_id
        owned = []
        for pid, session_factory in world.sessions.items():
            with session_factory() as db:
                owned.extend(db.query(Reservation).filter(Reservation.user_ref == customer_id).all())
        assert len(owned) == 1
        assert owned[0].user_ref == customer_id
        assert world.verify(proposal)
        assert not world.violations
    finally:
        world.close()
