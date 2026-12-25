import duckdb

from .replay import Observation


def observations(connection, files, start_ms, end_ms, window_ms, instruments, signals):
    columns = ("available_at_ms", "observed_at_ms", "sequence", "kind", "key",
               "bid_micro", "ask_micro", "bid_size", "ask_size", "value")
    projection = ", ".join(columns)
    schema = connection.execute(f"DESCRIBE SELECT {projection} FROM read_parquet(?)", [files]).fetchall()
    for name, dtype, *_ in schema:
        expected = "VARCHAR" if name in {"kind", "key"} else "BIGINT"
        if dtype != expected:
            raise ValueError(f"Parquet column {name} must use {expected}, received {dtype}")
    query = f"""
        SELECT {projection}
          FROM read_parquet(?)
         WHERE available_at_ms >= ? AND available_at_ms < ?
           AND ((kind = 'quote' AND key = ANY(?::VARCHAR[]))
             OR (kind = 'signal' AND key = ANY(?::VARCHAR[])))
         ORDER BY available_at_ms, observed_at_ms, sequence, kind, key
    """
    for left in range(start_ms, end_ms, window_ms):
        cursor = connection.execute(query, [files, left, min(left + window_ms, end_ms), instruments, signals])
        while batch := cursor.fetchmany(16_384):
            for row in batch:
                yield Observation(*row)


def connect(memory_limit, threads, temp_directory):
    return duckdb.connect(config={"memory_limit": memory_limit, "threads": str(threads),
                                  "temp_directory": str(temp_directory)})
