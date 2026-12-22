// Run with `npm test`. The assistant form's "hosted" hint follows the backend's host classification.

import assert from 'node:assert/strict';
import { test } from 'node:test';

import { isHosted, isPrivateHost } from '../src/utils/assistantProviders.js';

test('IPv4 shorthand, hex and octal loopback are not hosted', () => {
  for (const h of ['127.1', '0x7f.0.0.1', '0177.0.0.1', '2130706433', '0x7f000001', '127.0.1']) {
    assert.equal(isHosted('anthropic', `https://${h}:8000`), false, h);
  }
});

test('IPv6 loopback, ULA, link-local and mapped private are not hosted', () => {
  for (const h of ['[::1]', '[fc00::1]', '[fd12:3456::1]',
    '[::ffff:127.0.0.1]', '[::ffff:10.1.2.3]', '[::ffff:c0a8:1]']) {
    assert.equal(isHosted('anthropic', `https://${h}:8000`), false, h);
  }
});

test('link-local addresses are not local', () => {
  for (const h of ['169.254.169.254', '169.254.1.1', '[fe80::1]', '[febf::1]', '[::ffff:169.254.1.1]']) {
    assert.equal(isHosted('anthropic', `https://${h}`), true, h);
  }
});

test('public addresses and names stay hosted', () => {
  for (const h of ['8.8.8.8', '0x08080808', '[2606:4700::1111]', '[fec0::1]', '[::ffff:8.8.8.8]',
    '10.example.com', 'api.anthropic.com']) {
    assert.equal(isHosted('anthropic', `https://${h}`), true, h);
  }
  assert.equal(isPrivateHost('127.1'), true);
  assert.equal(isPrivateHost('[::1]'), true);
  assert.equal(isHosted('bedrock', ''), true);
  assert.equal(isHosted('anthropic', 'not a url'), true);
  assert.equal(isHosted('openai', 'https://8.8.8.8'), false);
});
