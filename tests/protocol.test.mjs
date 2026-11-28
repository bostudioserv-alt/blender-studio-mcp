import test from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const serverPath = path.join(__dirname, '..', 'server.mjs');

function rpcSequence(requests) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [serverPath], {
      stdio: ['pipe', 'pipe', 'pipe'],
    });
    const responses = [];
    let buffer = '';
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error('MCP server test timed out'));
    }, 8000);

    child.stdout.on('data', (chunk) => {
      buffer += chunk.toString('utf8');
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() || '';
      for (const line of lines) {
        if (!line.trim()) continue;
        responses.push(JSON.parse(line));
        if (responses.length >= requests.length) {
          clearTimeout(timer);
          child.kill();
          resolve(responses);
        }
      }
    });

    child.on('error', (err) => {
      clearTimeout(timer);
      reject(err);
    });

    for (const req of requests) {
      child.stdin.write(JSON.stringify(req) + '\n');
    }
  });
}

test('MCP stdio handshake, ping, and tools/list expose all 17 Blender tools', async () => {
  const responses = await rpcSequence([
    { jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2024-11-05' } },
    { jsonrpc: '2.0', id: 2, method: 'ping' },
    { jsonrpc: '2.0', id: 3, method: 'tools/list' },
    { jsonrpc: '2.0', id: 4, method: 'unknown/method' },
  ]);

  assert.equal(responses[0].result.serverInfo.name, 'blender-studio-mcp');
  assert.deepEqual(responses[1].result, {});
  const tools = responses[2].result.tools;
  assert.equal(tools.length, 17);
  const names = new Set(tools.map((t) => t.name));
  assert.ok(names.has('blender_create_studio_scene'));
  assert.ok(names.has('blender_import_svg_3d'));
  assert.ok(names.has('blender_render_image'));
  assert.ok(names.has('blender_polyhaven_apply_hdri'));
  assert.equal(responses[3].error.code, -32601);
});
