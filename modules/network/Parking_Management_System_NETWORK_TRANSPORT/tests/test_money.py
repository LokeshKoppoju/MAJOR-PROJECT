from sqlalchemy import create_engine
from app.money import install,paisa
from app.models import Payment

def test_paisa_backfill_is_non_destructive_and_repeatable():
    assert paisa('1.005')==101
    engine=create_engine('sqlite://')
    from sqlalchemy import MetaData
    m=MetaData()
    Payment.__table__.to_metadata(m)
    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE TABLE "{Payment.__tablename__}" (amount FLOAT NOT NULL)')
        conn.exec_driver_sql(f'INSERT INTO "{Payment.__tablename__}" VALUES (12.37)')
    # Include the foreign-key targets for SQLAlchemy metadata sorting.
    for t in Payment.metadata.tables.values():
        if t.name!=Payment.__tablename__:t.to_metadata(m)
    with engine.begin() as conn:
        for t in m.sorted_tables:
            if t.name!=Payment.__tablename__:t.create(conn)
    install(engine,m)
    install(engine,m)
    with engine.connect() as conn:
        assert tuple(conn.exec_driver_sql(f'SELECT amount,amount_paisa FROM "{Payment.__tablename__}"').first())==(12.37,1237)
