#!/usr/bin/env node
'use strict';

// Ciphertext comes through stdin so process listings never contain lyric data.
const fs = require('node:fs');
const MAX_BYTES = 8 * 1024 * 1024;

try {
  const input = fs.readFileSync(0, 'utf8');
  if (input.length > MAX_BYTES) throw new Error('input too large');
  const hex = input.replace(/\s/g, '');
  if (!hex || hex.length % 2 || !/^[0-9a-f]+$/i.test(hex)) {
    throw new Error('invalid hex');
  }
  // Bound inflation while chunks are emitted, before pako combines the output.
  // This process handles one request, so the hook never affects other callers.
  const pako = require('../vendor/pako.cjs');
  const onData = pako.Inflate.prototype.onData;
  pako.Inflate.prototype.onData = function (chunk) {
    this.qqmusicOutputBytes = (this.qqmusicOutputBytes || 0) + chunk.length;
    if (this.qqmusicOutputBytes > MAX_BYTES) throw new Error('output too large');
    onData.call(this, chunk);
  };
  const { decryptQrc } = require('../vendor/qrc-decoder.cjs');
  const text = decryptQrc(hex);
  if (typeof text !== 'string' || Buffer.byteLength(text, 'utf8') > MAX_BYTES) {
    throw new Error('invalid output');
  }
  process.stdout.write(text);
} catch (_) {
  // Do not print ciphertext, stack traces or paths from cached account data.
  process.stderr.write('QRC decode failed: malformed data or unavailable decoder\n');
  process.exitCode = 1;
}
