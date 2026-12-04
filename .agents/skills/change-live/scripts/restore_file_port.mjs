// Executed only in the isolated recovery runner. The app supplies both the
// session verifier and the permission-checked file port from its saved revision.
import { createHash, randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createSignIn } from './src/lib/sign-in/service';
import { files } from './src/lib/files/index';

const assert = (ok) => { if (!ok) throw new Error('The scratch application access check failed'); };
const input = JSON.parse(readFileSync(0, 'utf8'));
const baseURL = 'https://restore.example.invalid';
const mailbox = new Map();
const auth = createSignIn({ baseURL, databaseURL: process.env.AUTH_DATABASE_URL,
  secret: randomBytes(32).toString('hex') }, async (email, link) => { mailbox.set(email, link); });
async function requestLink(email) {
  const request = new Request(baseURL + '/api/auth/sign-in/magic-link', {
    method: 'POST', headers: { Origin: baseURL, 'Content-Type': 'application/json' },
    body: JSON.stringify({ email }),
  });
  const result = await auth.handler(request);
  assert(result.status === 200);
}
async function signIn(email) {
  await requestLink(email);
  const url = mailbox.get(email);
  assert(url && new URL(url).origin === baseURL);
  const response = await auth.handler(new Request(url));
  const cookie = response.headers.getSetCookie().map(value => value.split(';')[0]).join('; ');
  const identity = await auth.identity(new Headers({ Cookie: cookie }));
  assert(identity?.role === 'viewer');
  return identity;
}
try {
  const owner = await signIn(input.ownerEmail);
  const other = await signIn(input.otherEmail);
  assert(owner.userId === input.ownerId && other.userId !== owner.userId);
  const port = files();
  const data = await port.fetch(owner, input.rowId);
  assert(createHash('sha256').update(data).digest('hex') === input.sha256);
  let denied = false;
  try { await port.fetch(other, input.rowId); }
  catch (error) { denied = error.message === 'File is unavailable'; }
  assert(denied);
  await requestLink(input.uninvitedEmail);
  assert(!mailbox.has(input.uninvitedEmail) && await auth.identity(new Headers()) === null);
  process.stdout.write('owner-read other-user-refused uninvited-refused\n');
} finally { await auth.close(); }
