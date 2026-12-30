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
 * message that says what to do. head and tail stop at the same limit: one line can be as
 * long as the file. Named pipes, sockets and devices are refused, because reading one may
 * never end. A listing stops at a number of entries, and edit_file takes only small files,
 * because comparing the texts can block the server for minutes. These calls take turns; a
 * search, which can take long but needs little memory, does so only with its answer.
 *
 * The Dockerfile puts this file next to the package's index.js, so that both use the same
 * copy of the MCP SDK. It replaces four functions of Node's fs before the package is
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

export const MAX_EDIT = 32 * 1024;      // the file and the edits of one edit_file call together
export const MAX_ENTRIES = 10000;       // of all folders one listing shows
export const MAX_SEARCHED = 50000;      // search_files answers with the matches only, up to MAX_TEXT
export const TURN_SECONDS = 30;         // then the next call starts all the same: a folder on a dead disk may never answer

const LISTINGS = ['list_directory', 'list_directory_with_sizes', 'directory_tree', 'search_files'];

// The call under way: {tool, left: the bytes of text it may still read, entries: how many
// it may still list, root: the first folder it lists, refused: the error of a listing that
// was too long, names: the folders read to check paths, edits: the size of the edits}
const calls = new AsyncLocalStorage();

// Rounded up, so that a file just above a limit does not seem to have exactly that size.
const size = (bytes) => (bytes < MB ? `${Math.ceil(bytes / 1024)} KB` : `${(Math.ceil((bytes / MB) * 10) / 10).toFixed(1)} MB`);
const tooLargeToEdit = (what) => new Error(`${what}, and edit_file can work on ${size(MAX_EDIT)}, the file and the edits together`);

/** The size of an ordinary file; throws for what may never end. `stats` is undefined for a
 * file that cannot be looked at: then opening it fails too, with the package's own message. */
function sizeOf(file, stats) {
  if (!stats) return 0;
  if (stats.isFIFO() || stats.isSocket() || stats.isCharacterDevice() || stats.isBlockDevice()) {
    throw new Error(`${path.basename(file)} is a named pipe, socket or device, not a file that can be read`);
  }
  return stats.size;
}

const { readFile, open, readdir, opendir } = fs.promises;
const look = (file) => fs.promises.stat(file).catch(() => undefined);
const { createReadStream } = fs;

fs.promises.readFile = async (file, ...options) => {
  const call = calls.getStore();
  if (!call) return readFile(file, ...options);
  const bytes = sizeOf(file, await look(file));
  if (call.tool === 'edit_file' && bytes > call.left) throw tooLargeToEdit(`${path.basename(file)} has ${size(bytes)} and the edits ${size(call.edits)}`);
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
      throw new Error(`These lines have more than ${size(MAX_TEXT)} together, the most that one call can read. ` +
        'Ask for fewer lines; a single line longer than that cannot be read.');
    }
    return result;
  };
  return handle;
};

// Listings ask for the file types too; checking a path that does not exist reads a folder
// without them. The entries are counted first, so that not even their names are kept. In a
// tree every line is indented, so an entry deep down counts more than once.
fs.promises.readdir = async (folder, ...options) => {
  const call = calls.getStore();
  if (!call) return readdir(folder, ...options);
  if (!options[0]?.withFileTypes) {
    // The package does this for every name that does not exist and every link without a
    // target, for all of a call at once, and it reads each folder above too.
    if (!call.names.has(folder)) call.names.set(folder, readdir(folder, ...options));
    return call.names.get(folder);
  }
  if (!LISTINGS.includes(call.tool)) return readdir(folder, ...options);
  if (call.refused) throw call.refused;
  call.root ??= folder;
  const depth = path.relative(call.root, folder).split(path.sep).length;
  const cost = call.tool === 'directory_tree' ? 1 + Math.floor(depth / 20) : 1;
  const entries = await opendir(folder, { bufferSize: 1000 }).catch(() => []);     // then readdir fails too, and says why
  for await (const _ of entries) {
    if ((call.entries -= cost) < 0) {
      call.refused = new Error(call.tool === 'search_files'
        ? `More than ${MAX_SEARCHED} files and folders to search. Search in a smaller folder.`
        : `More than ${MAX_ENTRIES} files and folders to list${cost > 1 ? ' (deeply nested ones count more than once)' : ''}. List a smaller folder, or look for names with search_files.`);
      throw call.refused;
    }
  }
  return readdir(folder, ...options);
};

// read_media_file
fs.createReadStream = (file, ...options) => {
  if (!calls.getStore()) return createReadStream(file, ...options);
  try {
    const bytes = sizeOf(file, fs.statSync(file, { throwIfNoEntry: false }));
    if (bytes > MAX_MEDIA) {
      throw new Error(`${path.basename(file)} has ${size(bytes)}, and one call can read a file of ${size(MAX_MEDIA)} this way. Make a smaller copy of it.`);
    }
  } catch (error) {
    return new Readable({ read() { this.destroy(error); } });
  }
  return createReadStream(file, ...options);
};
syncBuiltinESMExports();

const last = { search: Promise.resolve(), answer: Promise.resolve() };

/** Resolves when what was written to stdout has left this process. */
async function answered() {
  do await new Promise((resolve) => setTimeout(resolve, 5));     // the answer is written after the handler returns
  while (process.stdout.writableLength > 0);
}

/** Runs `work` after what is before it in the queue, answers included: finished answers that
 * wait for mcp-proxy use as much memory as the reading does. */
function inTurn(work, queue = 'answer') {
  let timer;
  const late = last[queue].then(() => new Promise((resolve) => { timer = setTimeout(resolve, TURN_SECONDS * 1000).unref(); }));
  const result = last[queue].then(work);
  const done = result.then(answered, answered).then(() => clearTimeout(timer));
  last[queue] = Promise.race([done, late]);
  return result;
}

const { registerTool } = McpServer.prototype;
McpServer.prototype.registerTool = function limited(name, config, handler) {
  const work = async (args, ...rest) => {
    const call = calls.getStore();
    if (name === 'edit_file') {
      const edits = Buffer.byteLength(JSON.stringify(args.edits));
      if (edits > MAX_EDIT) throw tooLargeToEdit(`The edits have ${size(edits)}`);
      call.edits = edits;
      call.left = MAX_EDIT - edits;
    }
    const answer = await handler(args, ...rest);
    if (call.refused) throw call.refused;       // search_files goes on after an error, and would answer with a part
    if (name === 'search_files' && answer.content?.[0]?.text?.length > MAX_TEXT) {
      throw new Error(`The paths found have more than ${size(MAX_TEXT)} together. Use a narrower pattern or a smaller folder.`);
    }
    return answer;
  };
  const call = (...args) => calls.run(
    { tool: name, left: MAX_TEXT, names: new Map(), entries: name === 'search_files' ? MAX_SEARCHED : MAX_ENTRIES }, () => work(...args));
  const waits = name.startsWith('read_') || ['edit_file', 'get_file_info'].includes(name) || LISTINGS.includes(name);
  const search = (...args) => inTurn(() => call(...args).then((answer) => inTurn(() => answer)), 'search');
  const turn = name === 'search_files' ? search : (...args) => inTurn(() => call(...args));
  return registerTool.call(this, name, config, waits ? turn : call);
};

const { main } = await import('./index.js');
await main();
