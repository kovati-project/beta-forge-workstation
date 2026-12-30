/*
 * Entry point of the filesystem server in mcp-filesystem: the package's own server with
 * a limit on how much one call can read.
 *
 *   node limited.mjs <directory> [...]
 *
 * The package reads a whole file into memory, and the answer then exists several times
 * over: twice in the server's JSON and again in mcp-proxy. A data set of a few dozen MB
 * used up the container's memory, and every client lost its session. So a call that would
 * read more than MAX_TEXT (or, for an image or a sound file, MAX_MEDIA) is refused with a
 * message that says what to do, and calls that read take turns. head and tail stop
 * at the same limit: one line can be as long as the file. Named pipes, sockets and devices
 * are refused, because reading one may never end.
 *
 * The Dockerfile puts this file next to the package's index.js, so that both use the same
 * copy of the MCP SDK. It replaces three functions of Node's fs before the package is
 * loaded, and McpServer.registerTool, to know which reads belong to one call. A package
 * that stops using them fails tests/test_read_limits.py.
 */

import { AsyncLocalStorage } from 'node:async_hooks';
import fs from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
import path from 'node:path';
import { Readable } from 'node:stream';

import { McpServer } from '@modelcontextprotocol/server';

const MB = 1024 * 1024;
export const MAX_TEXT = MB;           // for all files of one call; far more than a model can use
export const MAX_MEDIA = 3 * MB;        // it is encoded, so the answer is longer

const calls = new AsyncLocalStorage(); // {left}: the bytes of text the call under way may still read

const size = (bytes) => (bytes < MB ? `${Math.ceil(bytes / 1024)} KB` : `${(bytes / MB).toFixed(1)} MB`);

/** The size of an ordinary file; throws for what may never end. `stats` is undefined for a
 * file that cannot be looked at: then opening it fails too, with the package's own message. */
function sizeOf(file, stats) {
  if (!stats) return 0;
  if (stats.isFIFO() || stats.isSocket() || stats.isCharacterDevice() || stats.isBlockDevice()) {
    throw new Error(`${path.basename(file)} is a named pipe, socket or device, not a file that can be read`);
  }
  return stats.size;
}

const { readFile, open } = fs.promises;
const look = (file) => fs.promises.stat(file).catch(() => undefined);
const { createReadStream } = fs;

fs.promises.readFile = async (file, ...options) => {
  const call = calls.getStore();
  if (!call) return readFile(file, ...options);
  const bytes = sizeOf(file, await look(file));
  if (bytes > MAX_TEXT) {
    throw new Error(`${path.basename(file)} has ${size(bytes)}, and one call can read ${size(MAX_TEXT)} of text. ` +
      'Read a part of it with read_text_file and "head" or "tail" (a number of lines).');
  }
  if (bytes > call.left) {
    throw new Error(`Not read: the files of this call have more than ${size(MAX_TEXT)} together. Read this one in another call.`);
  }
  call.left -= bytes;
  return readFile(file, ...options);
};

// What head and tail use: they read from the open file piece by piece.
fs.promises.open = async (file, flags, ...mode) => {
  const call = calls.getStore();
  if (!call || (flags ?? 'r') !== 'r') return open(file, flags, ...mode);
  sizeOf(file, await look(file));
  const handle = await open(file, flags, ...mode);
  const read = handle.read.bind(handle);
  handle.read = async (...args) => {
    const result = await read(...args);
    call.left -= result.bytesRead;
    if (call.left < 0) {
      throw new Error(`These lines have more than ${size(MAX_TEXT)} together, the most that one call can read. Ask for fewer lines.`);
    }
    return result;
  };
  return handle;
};

// read_media_file
fs.createReadStream = (file, ...options) => {
  if (!calls.getStore()) return createReadStream(file, ...options);
  try {
    const bytes = sizeOf(file, fs.statSync(file, { throwIfNoEntry: false }));
    if (bytes > MAX_MEDIA) {
      throw new Error(`${path.basename(file)} has ${size(bytes)}, and one call can read a file of ${size(MAX_MEDIA)} this way`);
    }
  } catch (error) {
    return new Readable({ read() { this.destroy(error); } });
  }
  return createReadStream(file, ...options);
};
syncBuiltinESMExports();

let last = Promise.resolve();

/** Resolves when what was written to stdout has left this process. */
async function answered() {
  do await new Promise((resolve) => setTimeout(resolve, 5));     // the answer is written after the handler returns
  while (process.stdout.writableLength > 0);
}

/** Runs `work` after the reads before it, answers included: finished answers that wait
 * for mcp-proxy use as much memory as the reading does. */
function inTurn(work) {
  const result = last.then(work);
  last = result.then(answered, answered);
  return result;
}

const { registerTool } = McpServer.prototype;
McpServer.prototype.registerTool = function limited(name, config, handler) {
  const call = (...args) => calls.run({ left: MAX_TEXT }, () => handler(...args));
  return registerTool.call(this, name, config, name.startsWith('read_') ? (...args) => inTurn(() => call(...args)) : call);
};

const { main } = await import('./index.js');
await main();
