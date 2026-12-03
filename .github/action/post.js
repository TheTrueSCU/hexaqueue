'use strict';

const path = require('node:path');
const { spawnSync } = require('node:child_process');

const script = path.resolve(__dirname, '..', 'scripts', 'action_post.py');
const res = spawnSync('python3', [script], { stdio: 'inherit' });
if (res.error) {
  console.warn(`Warning: post-cleanup shim failed: ${res.error.message}`);
}
process.exit(0);
