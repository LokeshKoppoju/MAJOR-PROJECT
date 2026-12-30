from contextlib import closing
from application import main
from application.support_api import support_db, customer_case_summary


def test_support_agent_projection_is_scoped_and_excludes_case_text(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'DB', tmp_path / 'support-summary.sqlite')
    with closing(main.dbconn()) as db:
        db.execute("INSERT INTO users(id,email,salt,password,role) VALUES(?,?,?,?,?)",
                   ('alice', 'alice@example.invalid', 's', 'p', 'customer'))
        db.execute("INSERT INTO users(id,email,salt,password,role) VALUES(?,?,?,?,?)",
                   ('bob', 'bob@example.invalid', 's', 'p', 'customer'))
    with closing(support_db()) as db:
        for index, (owner, kind, status) in enumerate([
            ('alice', 'COMPLAINT', 'OPEN'),
            ('alice', 'FEEDBACK', 'IN_PROGRESS'),
            ('alice', 'RATING', 'RESOLVED'),
            ('bob', 'COMPLAINT', 'OPEN'),
        ]):
            db.execute(
                "INSERT INTO support_cases(case_id,user_id,kind,subject,message,reservation_id,parking_id,rating,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (f'{index:032x}', owner, kind, 'private subject', 'private message body',
                 'booking-1' if kind == 'RATING' else None, 'PARK-001' if kind == 'RATING' else None,
                 5 if kind == 'RATING' else None, status, index+1, index+1),
            )
    summary = customer_case_summary('alice')
    assert summary == {
        'count': 3,
        'by_status': {'OPEN': 1, 'IN_PROGRESS': 1, 'RESOLVED': 1},
        'by_kind': {'COMPLAINT': 1, 'FEEDBACK': 1, 'RATING': 1},
    }
    assert 'private message body' not in str(summary)
    assert customer_case_summary('bob')['count'] == 1
