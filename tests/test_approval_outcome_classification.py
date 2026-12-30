"""A definitive remote rejection is not an uncertain possibly-applied mutation."""
from fastapi import HTTPException
from application.main import approval_failure_state


def test_authoritative_4xx_rejections_are_not_false_uncertainties():
    for code in (400,401,403,404,409,422):
        assert approval_failure_state(HTTPException(code,'rejected'))=='REJECTED'


def test_transient_or_unknown_write_outcomes_remain_uncertain_without_replay():
    for exc in (HTTPException(408),HTTPException(429),HTTPException(500),
                HTTPException(503),TimeoutError(),ConnectionError(),RuntimeError()):
        assert approval_failure_state(exc)=='UNCERTAIN'
