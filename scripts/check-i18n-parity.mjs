#!/usr/bin/env node
// Translation key parity check for front/public/i18n/*.json.
//
// Policy (see docs/0115-i18n-*): every locale may be partially translated and
// falls back to English at runtime. What must never happen is an ORPHAN key
// (present in a locale but absent from en.json), invalid JSON, or an empty
// English value. Full parity is reported, not enforced.
//
// Usage: node scripts/check-i18n-parity.mjs [--quiet]

import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const dir = 'front/public/i18n';
const quiet = process.argv.includes('--quiet');

function flatten(value, prefix = '', out = new Map()) {
  for (const [key, child] of Object.entries(value)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (child && typeof child === 'object' && !Array.isArray(child)) flatten(child, path, out);
    else out.set(path, child);
  }
  return out;
}

function load(file) {
  try {
    return JSON.parse(readFileSync(file, 'utf8'));
  } catch (error) {
    console.error(`INVALID JSON: ${file}\n  ${error.message}`);
    process.exitCode = 1;
    return null;
  }
}

const enFile = join(dir, 'en.json');
const en = load(enFile);
if (!en) process.exit(1);
const enKeys = flatten(en);

// LANDING.TITLE_ACCENT is intentionally empty (marketing title split in markup).
const EMPTY_ALLOWED = new Set(['LANDING.TITLE_ACCENT']);

const emptyEn = [...enKeys].filter(
  ([key, value]) => !EMPTY_ALLOWED.has(key) && (value === '' || value === null),
);
if (emptyEn.length) {
  console.error(`EMPTY ENGLISH VALUES (${emptyEn.length}):`);
  for (const [key] of emptyEn.slice(0, 20)) console.error(`  ${key}`);
  process.exitCode = 1;
}

const locales = readdirSync(dir)
  .filter((name) => name.endsWith('.json') && name !== 'en.json')
  .sort();

let orphans = 0;
const rows = [];

for (const name of locales) {
  const data = load(join(dir, name));
  if (!data) continue;
  const keys = flatten(data);
  const missing = [];
  for (const key of keys.keys()) {
    if (!enKeys.has(key)) {
      orphans++;
      if (missing.length < 10) missing.push(key);
    }
  }
  if (missing.length) {
    console.error(`ORPHAN KEYS in ${name} (not in en.json): ${missing.join(', ')}${keys.size > missing.length ? ', ...' : ''}`);
    process.exitCode = 1;
  }
  const translated = [...keys.keys()].filter((key) => enKeys.has(key) && keys.get(key) !== '' && keys.get(key) !== null).length;
  rows.push({ locale: name.replace('.json', ''), coverage: (translated / enKeys.size) * 100 });
}

if (!quiet) {
  console.log(`English keys: ${enKeys.size}`);
  console.log('Locale  Coverage');
  for (const row of rows) console.log(`${row.locale.padEnd(7)} ${row.coverage.toFixed(1)}%`);
}

if (orphans) console.error(`\nFAILED: ${orphans} orphan key(s). Remove them or add them to en.json.`);
else if (!process.exitCode) console.log('\nOK: no orphan keys, English values non-empty, JSON valid.');
