#!/usr/bin/env node
// OpenSmith encrypted-backup envelope helper (Node.js, Windows/any OS with Node).
//
// This implements the *same* on-disk format as scripts/backup.sh (OpenSSL CLI):
//
//   line 1:  OPENSMITH-BACKUP-ENC-V1\n
//   line 2:  <header JSON>\n
//   body:    "Salted__" || salt(8) || AES-256-CBC(PKCS#7, payload)
//   trailer: HMAC-SHA256( key = raw backup key, data = line1 || line2 || body )
//
// Key derivation: PBKDF2-HMAC-SHA256(passphrase = 64 lowercase hex chars of the
// key file, salt = the 8-byte salt in the body, iterations = 600000, dkLen = 48)
// -> first 32 bytes = AES-256 key, next 16 bytes = IV.  This is exactly what
// `openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -md sha256 -salt -pass file:KEY`
// does.  The HMAC key is the raw 32 bytes decoded from the hex key.  The header
// is authenticated as additional data (it is part of the HMAC input) and is not
// encrypted; it contains no secret material (only a non-reversible key id).
//
// Exit codes (stable; consumed by restore.ps1):
//   0  success
//   1  unexpected I/O or internal error
//   2  usage / configuration error (including an invalid key file)
//   3  wrong backup key (header key_id does not match the supplied key)
//   4  integrity failure (HMAC mismatch, bad header, tampered/corrupt file)
//
// Usage:
//   node scripts/backup-crypto.mjs encrypt --key-file KEYFILE --in PAYLOAD --out ENVELOPE [--app-version V] [--created ISO]
//   node scripts/backup-crypto.mjs decrypt --key-file KEYFILE --in ENVELOPE --out PAYLOAD
//   node scripts/backup-crypto.mjs info --in ENVELOPE            (prints header JSON; no key needed)
//   node scripts/backup-crypto.mjs keyid --key-file KEYFILE      (prints the non-secret key id)

import {
  createCipheriv,
  createDecipheriv,
  createHash,
  createHmac,
  pbkdf2Sync,
  randomBytes,
  timingSafeEqual,
} from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';

const MAGIC = Buffer.from('OPENSMITH-BACKUP-ENC-V1\n', 'ascii');
const MAGIC_TEXT = 'OPENSMITH-BACKUP-ENC-V1';
const ITERATIONS = 600000;
const KDF_DIGEST = 'sha256';
const FORMAT = 'opensmith-encrypted-backup';
const VERSION = 1;
const PAYLOAD_FORMAT = 'opensmith-backup-payload-v1';
const ENC = 'openssl-salted-v1';
const TAG_BYTES = 32; // HMAC-SHA256
const KEY_BYTES = 32;

class CliError extends Error {
  constructor(message, code = 1) {
    super(message);
    this.code = code;
  }
}

function fail(message, code = 1) {
  throw new CliError(message, code);
}

function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i += 1) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (next === undefined || next.startsWith('--')) {
        out[key] = true;
      } else {
        out[key] = next;
        i += 1;
      }
    } else {
      out._.push(a);
    }
  }
  return out;
}

function requireArg(args, name) {
  const v = args[name];
  if (typeof v !== 'string' || v.length === 0) fail(`missing required option --${name}`, 2);
  return v;
}

/** Read a key file: exactly 64 hex characters = 32 random bytes. Returns lowercase hex. */
function loadKeyHex(keyFile) {
  let text;
  try {
    text = readFileSync(keyFile, 'utf8');
  } catch (err) {
    fail(`cannot read backup key file: ${err.code || err.message}`, 2);
  }
  const hex = text.trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(hex)) {
    fail('backup key is invalid: expected 32 random bytes as 64 hex characters', 2);
  }
  return hex;
}

/** Non-secret key identifier: first 16 hex chars of SHA-256(raw 32-byte key). */
function keyId(hex) {
  return createHash('sha256').update(Buffer.from(hex, 'hex')).digest('hex').slice(0, 16);
}

/** Derive AES-256 key + IV exactly like `openssl enc -pbkdf2 -iter 600000 -md sha256`. */
function derive(hex, salt) {
  // OpenSSL treats the passphrase as the file bytes (the 64-char hex text).
  const dk = pbkdf2Sync(Buffer.from(hex, 'utf8'), salt, ITERATIONS, 48, KDF_DIGEST);
  return { key: dk.subarray(0, 32), iv: dk.subarray(32, 48) };
}

function hmac(hex, ...parts) {
  const h = createHmac('sha256', Buffer.from(hex, 'hex'));
  for (const p of parts) h.update(p);
  return h.digest();
}

function validateHeader(header) {
  if (!header || typeof header !== 'object' || Array.isArray(header)) fail('backup header is not a JSON object', 4);
  if (header.format !== FORMAT) fail('backup header has an unsupported format', 4);
  if (header.version !== VERSION) fail(`unsupported backup envelope version: ${header.version}`, 4);
  if (header.cipher !== 'aes-256-cbc') fail('unsupported backup cipher', 4);
  if (header.mac !== 'hmac-sha256') fail('unsupported backup MAC', 4);
  if (header.kdf !== 'pbkdf2-hmac-sha256') fail('unsupported backup KDF', 4);
  if (header.iterations !== ITERATIONS) fail('unsupported backup KDF iteration count', 4);
  if (header.digest !== KDF_DIGEST) fail('unsupported backup KDF digest', 4);
  if (header.enc !== ENC) fail('unsupported encrypted body encoding', 4);
  if (header.payload_format !== PAYLOAD_FORMAT) fail('unsupported backup payload format', 4);
  if (typeof header.key_id !== 'string' || !/^[0-9a-f]{16}$/.test(header.key_id)) fail('backup header key_id is malformed', 4);
}

function cmdEncrypt(args) {
  const keyFile = requireArg(args, 'key-file');
  const inFile = requireArg(args, 'in');
  const outFile = requireArg(args, 'out');
  const hex = loadKeyHex(keyFile);
  let payload;
  try {
    payload = readFileSync(inFile);
  } catch (err) {
    fail(`cannot read payload: ${err.code || err.message}`, 1);
  }
  if (payload.length === 0) fail('refusing to encrypt an empty payload', 1);

  const created = typeof args.created === 'string'
    ? args.created
    : new Date().toISOString().replace(/\.\d+Z$/, 'Z');
  const appVersion = typeof args['app-version'] === 'string' ? args['app-version'] : 'unknown';
  const header = {
    format: FORMAT,
    version: VERSION,
    cipher: 'aes-256-cbc',
    mac: 'hmac-sha256',
    kdf: 'pbkdf2-hmac-sha256',
    iterations: ITERATIONS,
    digest: KDF_DIGEST,
    key_id: keyId(hex),
    created_utc: created,
    app_version: appVersion,
    payload_format: PAYLOAD_FORMAT,
    enc: ENC,
  };
  const prefix = Buffer.concat([MAGIC, Buffer.from(`${JSON.stringify(header)}\n`, 'utf8')]);
  const salt = randomBytes(8);
  const { key, iv } = derive(hex, salt);
  let ciphertext;
  try {
    const cipher = createCipheriv('aes-256-cbc', key, iv);
    ciphertext = Buffer.concat([cipher.update(payload), cipher.final()]);
  } catch (err) {
    fail(`encryption failed: ${err.message}`, 1);
  }
  const body = Buffer.concat([Buffer.from('Salted__', 'ascii'), salt, ciphertext]);
  const tag = hmac(hex, prefix, body);
  try {
    writeFileSync(outFile, Buffer.concat([prefix, body, tag]), { mode: 0o600 });
  } catch (err) {
    fail(`cannot write encrypted backup: ${err.code || err.message}`, 1);
  }
  process.stdout.write(`key_id=${header.key_id} cipher=aes-256-cbc kdf=pbkdf2-hmac-sha256 iterations=${ITERATIONS}\n`);
}

function cmdDecrypt(args) {
  const keyFile = requireArg(args, 'key-file');
  const inFile = requireArg(args, 'in');
  const outFile = requireArg(args, 'out');
  let buf;
  try {
    buf = readFileSync(inFile);
  } catch (err) {
    fail(`cannot read backup file: ${err.code || err.message}`, 2);
  }
  if (buf.length < MAGIC.length + 2 + 24 + TAG_BYTES) fail('file is too short to be an encrypted OpenSmith backup', 4);
  if (!buf.subarray(0, MAGIC.length).equals(MAGIC)) fail('not an encrypted OpenSmith backup (bad magic)', 4);
  const nl = buf.indexOf(0x0a, MAGIC.length);
  if (nl < 0) fail('backup header line is not terminated', 4);
  let header;
  try {
    header = JSON.parse(buf.subarray(MAGIC.length, nl).toString('utf8'));
  } catch {
    fail('backup header is not valid JSON', 4);
  }
  validateHeader(header);

  const hex = loadKeyHex(keyFile);
  if (header.key_id !== keyId(hex)) {
    fail('wrong backup key (header key_id does not match the supplied key)', 3);
  }
  const body = buf.subarray(0, buf.length - TAG_BYTES);
  const tag = buf.subarray(buf.length - TAG_BYTES);
  const expected = hmac(hex, body);
  if (tag.length !== expected.length || !timingSafeEqual(tag, expected)) {
    fail('backup integrity check failed: HMAC-SHA256 mismatch (file was tampered with or corrupted)', 4);
  }
  const encbody = body.subarray(nl + 1);
  if (encbody.length < 24 || encbody.subarray(0, 8).toString('ascii') !== 'Salted__') {
    fail('malformed encrypted body', 4);
  }
  const salt = encbody.subarray(8, 16);
  const ciphertext = encbody.subarray(16);
  const { key, iv } = derive(hex, salt);
  let payload;
  try {
    const decipher = createDecipheriv('aes-256-cbc', key, iv);
    payload = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
  } catch {
    fail('decryption failed after successful integrity check (unexpected cipher error)', 4);
  }
  try {
    writeFileSync(outFile, payload, { mode: 0o600 });
  } catch (err) {
    fail(`cannot write decrypted payload: ${err.code || err.message}`, 1);
  }
  process.stdout.write(`key_id=${header.key_id} decrypted_bytes=${payload.length}\n`);
}

function cmdInfo(args) {
  const inFile = requireArg(args, 'in');
  let buf;
  try {
    buf = readFileSync(inFile);
  } catch (err) {
    fail(`cannot read backup file: ${err.code || err.message}`, 2);
  }
  if (buf.length < MAGIC.length || !buf.subarray(0, MAGIC.length).equals(MAGIC)) fail('not an encrypted OpenSmith backup (bad magic)', 4);
  const nl = buf.indexOf(0x0a, MAGIC.length);
  if (nl < 0) fail('backup header line is not terminated', 4);
  let header;
  try {
    header = JSON.parse(buf.subarray(MAGIC.length, nl).toString('utf8'));
  } catch {
    fail('backup header is not valid JSON', 4);
  }
  validateHeader(header);
  process.stdout.write(`${JSON.stringify(header)}\n`);
}

function cmdKeyId(args) {
  const keyFile = requireArg(args, 'key-file');
  process.stdout.write(`${keyId(loadKeyHex(keyFile))}\n`);
}

function usage() {
  process.stderr.write(
    'Usage: node scripts/backup-crypto.mjs <encrypt|decrypt|info|keyid> [options]\n'
    + '  encrypt --key-file KEY --in PAYLOAD --out ENVELOPE [--app-version V] [--created ISO]\n'
    + '  decrypt --key-file KEY --in ENVELOPE --out PAYLOAD\n'
    + '  info --in ENVELOPE\n'
    + '  keyid --key-file KEY\n',
  );
}

function main() {
  const args = parseArgs(process.argv.slice(2));
  const command = args._[0];
  if (command === 'encrypt') return cmdEncrypt(args);
  if (command === 'decrypt') return cmdDecrypt(args);
  if (command === 'info') return cmdInfo(args);
  if (command === 'keyid') return cmdKeyId(args);
  usage();
  process.exit(2);
}

try {
  main();
} catch (err) {
  if (err instanceof CliError) {
    process.stderr.write(`ERROR: ${err.message}\n`);
    process.exit(err.code);
  }
  process.stderr.write(`ERROR: ${err && err.stack ? err.stack : String(err)}\n`);
  process.exit(1);
}
