"""Integer paisa storage with a decimal boundary for the existing INR JSON API."""
from decimal import Decimal,ROUND_HALF_UP
from sqlalchemy import BigInteger,TypeDecorator,inspect,event

def paisa(value):
    return int((Decimal(str(value))*100).quantize(Decimal('1'),rounding=ROUND_HALF_UP))

class INR(TypeDecorator):
    impl=BigInteger
    cache_ok=True
    def process_bind_param(self,value,dialect):
        return paisa(value) if value is not None else None
    def process_result_value(self,value,dialect):
        return int(value)/100 if value is not None else None

def mirror(mapper,connection,target):
    # Original columns stay writable for existing NOT NULL constraints and rollback.
    for column in mapper.columns:
        if isinstance(column.type,INR):
            key=column.name.removesuffix('_paisa')
            value=getattr(target,key)
            if value is None and column.default is not None:value=column.default.arg
            if value is not None:
                value=paisa(value)/100
                setattr(target,key,value)
            setattr(target,'_legacy_'+key,value)

def install(engine,metadata):
    with engine.begin() as conn:
        for table in metadata.sorted_tables:
            cols=[c for c in table.columns if isinstance(c.type,INR)]
            if not cols:continue
            names={c['name'] for c in inspect(conn).get_columns(table.name)}
            for column in cols:
                name=column.name
                old=name.removesuffix('_paisa')
                # Identifiers come exclusively from the application's own ORM metadata.
                if name not in names:
                    conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{name}" BIGINT')
                conn.exec_driver_sql(f'UPDATE "{table.name}" SET "{name}"=CAST(ROUND(CAST("{old}" AS NUMERIC)*100) AS BIGINT) '
                     f'WHERE "{name}" IS NULL AND "{old}" IS NOT NULL')
