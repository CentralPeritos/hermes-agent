'use strict';
// Preload (NODE_OPTIONS=--require=<this file>): one `next build` at a time on this host.
// Every other node process returns at once. The queue fails open: it never blocks a build for good.
(() => {
  if (!require('node:worker_threads').isMainThread) return;
  if (!/[\\/](next[\\/]dist[\\/]bin|\.bin)[\\/]next$/.test(process.argv[1] || '')) return;
  if (process.argv[2] !== 'build') return;
  try {
    const fs = require('node:fs');
    const { spawnSync } = require('node:child_process');
    const lock = process.env.CENTRAL_NEXT_QUEUE_LOCK || `/tmp/central-next-build-${process.getuid()}.lock`;
    const wait = process.env.CENTRAL_NEXT_QUEUE_WAIT_S || '600';
    // The lock belongs to the open file, which this process keeps until it exits (even if killed).
    const fd = fs.openSync(lock, 'a');
    const flock = (args) => spawnSync('flock', [...args, '3'], { stdio: ['ignore', 'ignore', 'inherit', fd] });
    if (flock(['-n']).status === 0) return;
    process.stderr.write(`[next-queue] another next build is running; waiting up to ${wait}s\n`);
    const got = flock(['-w', wait]).status === 0;
    process.stderr.write(got ? '[next-queue] my turn\n' : '[next-queue] wait expired; building without the queue\n');
  } catch (error) {
    process.stderr.write(`[next-queue] unavailable (${error.code || error.name}); building without the queue\n`);
  }
})();
