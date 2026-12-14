"""Read all user tables for the incremental window transaction check."""
import re


def capture(cn):
    result={}
    tables=sorted(r.table_name for r in cn.cursor().tables(tableType='TABLE'))
    for table in tables:
        if not re.fullmatch(r'[A-Za-z0-9_]+',table):raise ValueError('Unsupported table name')
        cur=cn.cursor();cur.execute('SELECT * FROM ['+table+']')
        columns=tuple(x[0] for x in cur.description)
        rows={}
        key_index=columns.index('strName') if table=='System' else 0
        for record in cur:
            values=tuple(bytes(v) if isinstance(v,(bytes,bytearray)) else v for v in record)
            key=values[key_index]
            if key in rows:raise ValueError('Duplicate table key')
            rows[key]=values
        result[table]=(columns,rows)
    return result
