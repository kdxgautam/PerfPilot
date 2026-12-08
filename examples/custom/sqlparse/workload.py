"""Trusted workload for sqlparse: split, parse and reformat a mixed SQL script.

Imported from the repository root inside the container. setup() builds the script once per
sample so only parsing and formatting are timed.
"""

import sqlparse

SCRIPT: list[str] = []

TEMPLATES = (
    "select o.id, o.total * 1.{i} as gross, c.name, count(l.id) as lines "
    "from orders o join customers c on c.id = o.customer_id "
    "left join order_lines l on l.order_id = o.id "
    "where o.created_at >= '2024-01-{d:02d}' and (c.region = 'r{i}' or c.vip = true) "
    "group by o.id, o.total, c.name having count(l.id) > {i} order by gross desc limit 50;",
    "insert into audit_log (event, actor, payload, created_at) values "
    "('update', 'user{i}', '{{\"k\": {i}}}', now()), ('delete', 'svc{i}', null, now());",
    "update inventory set qty = qty - {i}, updated_at = current_timestamp "
    "where sku in (select sku from reservations where batch = {i} and state <> 'void');",
    "with recent as (select user_id, max(ts) as last_seen from events "
    "where ts > now() - interval '{d} days' group by user_id) "
    "select u.email, case when r.last_seen is null then 'inactive' "
    "when r.last_seen < now() - interval '1 day' then 'idle' else 'active' end as status "
    "from users u left join recent r using (user_id) where u.id % {i} = 0;",
    "create table if not exists t_{i} (id bigint primary key, name varchar(64) not null, "
    "price numeric(10, 2) default 0, tags text[], created_at timestamp default now());",
)


def setup():
    SCRIPT[:] = ["\n".join(TEMPLATES[i % len(TEMPLATES)].format(i=i, d=i % 28 + 1)
                           for i in range(180))]


def workload():
    sql = SCRIPT[0]
    for statement in sqlparse.parse(sql):
        statement.get_type()
    sqlparse.format(sql, reindent=True, keyword_case="upper", identifier_case="lower")
    sqlparse.split(sql)
