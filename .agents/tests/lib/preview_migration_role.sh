#!/bin/sh
# Use the starter’s PostgreSQL client and its real staged settings to check each role’s ordinary reads.
set -eu
. /settings/settings
exec node --input-type=module - "$1" <<'JS'
import assert from 'node:assert/strict';
import pg from 'pg';

async function verify(connectionString, expectedRole, permitted, forbidden) {
  const client = new pg.Client({ connectionString });
  await client.connect();
  try {
    assert.equal((await client.query('select current_user as role')).rows[0].role, expectedRole);
    assert.equal((await client.query(permitted)).rows[0].count, '0');
    const grant = await client.query(
      "select has_table_privilege(current_user, c.oid, 'select') as allowed from pg_catalog.pg_class c " +
      "join pg_catalog.pg_namespace n on n.oid=c.relnamespace where n.nspname=$1 and c.relname=$2", forbidden);
    assert.equal(grant.rows[0].allowed, false);
  } finally {
    await client.end();
  }
}

try {
  assert.equal(process.env.MIGRATION_DATABASE_URL, undefined);
  await verify(process.env.DATABASE_URL, 'tool_app', 'select count(*) from public.records', ['sign_in','account']);
  if (process.argv[2] === 'web') {
    await verify(process.env.AUTH_DATABASE_URL, 'tool_auth', 'select count(*) from sign_in.account', ['public','records']);
  } else {
    assert.equal(process.argv[2], 'worker');
    assert.equal(process.env.AUTH_DATABASE_URL, undefined);
  }
} catch {
  process.exitCode = 1;
}
JS
