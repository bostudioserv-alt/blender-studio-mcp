#!/usr/bin/env node
/**
 * Blender Studio MCP Server (Zero-Dependency Node.js JSON-RPC 2.0 over stdio).
 * Dual-Mode Architecture:
 *   - Live GUI Mode: talks to Blender 5.3 addon on 127.0.0.1:9876 for real-time viewport control.
 *   - Headless Mode: runs Blender 5.3 --background automatically when GUI is closed (or mode="headless"),
 *     so agents can ALWAYS model, shade, animate, extrude 3D SVG logos, and render with Cycles GPU (OptiX/CUDA/Metal) or CPU!
 */

import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import readline from 'node:readline';
import { spawn, execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { fileURLToPath } from 'node:url';

const execFileAsync = promisify(execFile);
const __filename = fileURLToPath(import.meta.url);
const SERVER_DIR = path.dirname(__filename);
const OPS_SCRIPT = path.join(SERVER_DIR, 'blender_ops.py');
function detectBlenderExe() {
  if (process.env.BLENDER_PATH) return process.env.BLENDER_PATH;
  if (process.platform === 'win32') {
    const candidates = [
      'C:\\Program Files\\Blender Foundation\\Blender 5.3\\blender.exe',
      'C:\\Program Files\\Blender Foundation\\Blender 5.0\\blender.exe',
      'C:\\Program Files\\Blender Foundation\\Blender 4.4\\blender.exe',
      'C:\\Program Files\\Blender Foundation\\Blender 4.3\\blender.exe',
      'C:\\Program Files\\Blender Foundation\\Blender 4.2\\blender.exe',
    ];
    for (const c of candidates) {
      if (fs.existsSync(c)) return c;
    }
    return 'blender';
  }
  if (process.platform === 'darwin') {
    const macApp = '/Applications/Blender.app/Contents/MacOS/Blender';
    return fs.existsSync(macApp) ? macApp : 'blender';
  }
  return 'blender';
}
const BLENDER_EXE = detectBlenderExe();
const LIVE_HOST = '127.0.0.1';
const LIVE_PORT = Number(process.env.BLENDER_MCP_PORT || 9876);
const ASSETS_DIR = process.env.BLENDER_ASSETS_DIR || path.join(os.homedir(), '.blender-studio-mcp', 'polyhaven');

function isLivePortOpen(timeoutMs = 350) {
  return new Promise((resolve) => {
    const sock = net.createConnection({ host: LIVE_HOST, port: LIVE_PORT });
    const done = (ok) => {
      try { sock.destroy(); } catch {}
      resolve(ok);
    };
    sock.setTimeout(timeoutMs);
    sock.once('connect', () => done(true));
    sock.once('timeout', () => done(false));
    sock.once('error', () => done(false));
  });
}

function sendLiveCommand(op, args = {}, timeoutMs = 240000) {
  return new Promise((resolve, reject) => {
    const sock = net.createConnection({ host: LIVE_HOST, port: LIVE_PORT });
    let buf = '';
    sock.setTimeout(timeoutMs);
    sock.once('connect', () => {
      sock.write(JSON.stringify({ op, args }) + '\n');
    });
    sock.on('data', (chunk) => {
      buf += chunk.toString('utf8');
      if (buf.includes('\n')) {
        sock.end();
      }
    });
    sock.once('end', () => {
      try {
        resolve(JSON.parse(buf.trim()));
      } catch (e) {
        reject(new Error(`Invalid JSON from Blender live bridge: ${buf.slice(0, 300)}`));
      }
    });
    sock.once('timeout', () => {
      sock.destroy();
      reject(new Error('Live Blender command timed out.'));
    });
    sock.once('error', (err) => reject(err));
  });
}

async function runHeadlessCommand(op, args = {}, blendFile = '', timeoutMs = 300000) {
  if (!fs.existsSync(BLENDER_EXE)) {
    return { ok: false, error: `Blender binary not found at ${BLENDER_EXE}` };
  }
  const tag = `bmcp_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
  const reqFile = path.join(os.tmpdir(), `${tag}_req.json`);
  const resFile = path.join(os.tmpdir(), `${tag}_res.json`);
  fs.writeFileSync(reqFile, JSON.stringify({ op, args }), 'utf8');

  const cliArgs = ['--background'];
  if (blendFile && fs.existsSync(blendFile)) {
    cliArgs.push(blendFile);
  }
  cliArgs.push('--python', OPS_SCRIPT, '--', reqFile, resFile);

  try {
    const { stdout, stderr } = await execFileAsync(BLENDER_EXE, cliArgs, {
      windowsHide: true,
      timeout: timeoutMs,
      maxBuffer: 16 * 1024 * 1024,
    });
    if (fs.existsSync(resFile)) {
      const parsed = JSON.parse(fs.readFileSync(resFile, 'utf8'));
      parsed._execution_mode = 'headless';
      return parsed;
    }
    return {
      ok: false,
      error: 'Blender exited without writing result JSON.',
      stdout: (stdout || '').slice(-2000),
      stderr: (stderr || '').slice(-2000),
    };
  } catch (err) {
    return {
      ok: false,
      error: err.message,
      stdout: (err.stdout || '').slice(-2000),
      stderr: (err.stderr || '').slice(-2000),
    };
  } finally {
    try { fs.unlinkSync(reqFile); } catch {}
    try { fs.unlinkSync(resFile); } catch {}
  }
}

async function executeBlender(op, args = {}) {
  const mode = String(args.mode || 'auto').toLowerCase();
  const blendFile = args.blend_file || '';
  const liveUp = mode !== 'headless' && !blendFile ? await isLivePortOpen() : false;

  if (mode === 'live') {
    if (!(await isLivePortOpen())) {
      return {
        ok: false,
        error: 'Live Blender GUI is not connected on 127.0.0.1:9876. Call blender_launch_gui first or use mode="headless".',
      };
    }
    const res = await sendLiveCommand(op, args);
    res._execution_mode = 'live_gui';
    return res;
  }

  if (mode === 'auto' && liveUp) {
    const res = await sendLiveCommand(op, args);
    res._execution_mode = 'live_gui';
    return res;
  }

  return runHeadlessCommand(op, args, blendFile);
}

async function launchBlenderGui(args = {}) {
  if (!fs.existsSync(BLENDER_EXE)) {
    return { ok: false, error: `Blender binary not found at ${BLENDER_EXE}` };
  }
  if ((await isLivePortOpen()) && !args.blend_file) {
    return { ok: true, status: 'already_running', host: LIVE_HOST, port: LIVE_PORT };
  }
  const launchArgs = [];
  if (args.blend_file && fs.existsSync(args.blend_file)) {
    launchArgs.push(args.blend_file);
  }
  // Launch completely detached via WScript.Shell so exiting MCP never kills user's Blender window
  const quotedArgs = launchArgs.map((a) => `""${a.replace(/"/g, '""')}""`).join(' ');
  const vbsPath = path.join(os.tmpdir(), `launch_blender_${Date.now()}.vbs`);
  const cmdStr = `""${BLENDER_EXE}""${quotedArgs ? ' ' + quotedArgs : ''}`;
  fs.writeFileSync(vbsPath, `Set s = CreateObject("WScript.Shell")\ns.Run "${cmdStr}", 1, False\n`, 'utf8');
  spawn('wscript.exe', [vbsPath], { detached: true, stdio: 'ignore', windowsHide: true }).unref();

  for (let i = 0; i < 20; i++) {
    await new Promise((r) => setTimeout(r, 500));
    if (await isLivePortOpen(300)) {
      try { fs.unlinkSync(vbsPath); } catch {}
      const ping = await sendLiveCommand('ping', {});
      return { ok: true, status: 'launched_and_connected', ...ping };
    }
  }
  try { fs.unlinkSync(vbsPath); } catch {}
  return {
    ok: true,
    status: 'launched_still_booting',
    note: 'Blender GUI launched; wait 2-3s and call blender_ping to verify live bridge on 127.0.0.1:9876.',
  };
}

async function polyhavenSearch(args = {}) {
  const assetType = String(args.type || 'hdris').toLowerCase(); // hdris | textures | models
  const query = String(args.query || '').toLowerCase().trim();
  const limit = Math.min(20, Math.max(1, Number(args.limit) || 10));
  const res = await fetch(`https://api.polyhaven.com/assets?t=${encodeURIComponent(assetType)}`, {
    headers: { 'User-Agent': 'Blender-Studio-MCP/1.0' },
    signal: AbortSignal.timeout(15000),
  });
  if (!res.ok) return { ok: false, error: `PolyHaven HTTP ${res.status}` };
  const data = await res.json();
  const tokens = query.split(/\s+/).filter(Boolean);
  const matches = [];
  for (const [id, info] of Object.entries(data)) {
    const hay = `${id} ${info.name || ''} ${(info.categories || []).join(' ')} ${(info.tags || []).join(' ')}`.toLowerCase();
    if (tokens.every((t) => hay.includes(t))) {
      matches.push({
        id,
        name: info.name,
        categories: info.categories || [],
        tags: (info.tags || []).slice(0, 8),
        download_count: info.download_count || 0,
      });
    }
  }
  matches.sort((a, b) => b.download_count - a.download_count);
  return { ok: true, type: assetType, total_matches: matches.length, items: matches.slice(0, limit) };
}

async function polyhavenApplyHdri(args = {}) {
  const assetId = String(args.asset_id || '').trim();
  const resolution = String(args.resolution || '2k').toLowerCase();
  if (!assetId) return { ok: false, error: 'Missing PolyHaven asset_id (use blender_polyhaven_search first).' };

  fs.mkdirSync(ASSETS_DIR, { recursive: true });
  const localPath = path.join(ASSETS_DIR, `${assetId}_${resolution}.hdr`);

  if (!fs.existsSync(localPath)) {
    const metaRes = await fetch(`https://api.polyhaven.com/files/${encodeURIComponent(assetId)}`, {
      headers: { 'User-Agent': 'Blender-Studio-MCP/1.0' },
      signal: AbortSignal.timeout(15000),
    });
    if (!metaRes.ok) return { ok: false, error: `PolyHaven files API HTTP ${metaRes.status}` };
    const meta = await metaRes.json();
    const url =
      meta?.hdri?.[resolution]?.hdr?.url ||
      meta?.hdri?.['2k']?.hdr?.url ||
      meta?.hdri?.['1k']?.hdr?.url;
    if (!url) return { ok: false, error: `No HDR download URL found for '${assetId}' at ${resolution}.` };

    const dl = await fetch(url, { signal: AbortSignal.timeout(60000) });
    if (!dl.ok) return { ok: false, error: `Failed downloading HDRI: HTTP ${dl.status}` };
    const arrBuf = await dl.arrayBuffer();
    fs.writeFileSync(localPath, Buffer.from(arrBuf));
  }

  return executeBlender('apply_hdri', {
    ...args,
    hdri_path: localPath,
  });
}

const MODE_PROP = {
  mode: {
    type: 'string',
    enum: ['auto', 'live', 'headless'],
    description: 'Execution mode: auto (live GUI if open, else headless), live, or headless.',
  },
  blend_file: {
    type: 'string',
    description: 'Optional existing .blend file to open in headless mode (original is never overwritten unless save_blend_path equals it).',
  },
  save_blend_path: {
    type: 'string',
    description: 'Optional output .blend file path to save the scene after the operation.',
  },
};

const TOOLS = [
  {
    name: 'blender_ping',
    description: 'Check Blender installation, Cycles GPU (OptiX/CUDA/Metal) status, and whether the Live Blender GUI bridge (127.0.0.1:9876) is connected.',
    inputSchema: { type: 'object', properties: { ...MODE_PROP } },
  },
  {
    name: 'blender_launch_gui',
    description: 'Launch interactive Blender GUI with the MCP live bridge auto-connected on 127.0.0.1:9876.',
    inputSchema: {
      type: 'object',
      properties: {
        blend_file: { type: 'string', description: 'Optional .blend file to open in GUI.' },
      },
    },
  },
  {
    name: 'blender_get_scene_info',
    description: 'Inspect active Blender scene: all objects, transforms, dimensions, cameras, lights, materials, render engine, and frame range.',
    inputSchema: { type: 'object', properties: { ...MODE_PROP } },
  },
  {
    name: 'blender_get_object_info',
    description: 'Get detailed info for one Blender object (transforms, world bounding box, mesh vertex/poly counts, modifiers, materials).',
    inputSchema: {
      type: 'object',
      required: ['name'],
      properties: { name: { type: 'string' }, ...MODE_PROP },
    },
  },
  {
    name: 'blender_execute_python',
    description: 'Execute arbitrary Blender Python (bpy) script in Live GUI or Headless Blender. Set RESULT = {...} inside your code to return structured JSON.',
    inputSchema: {
      type: 'object',
      required: ['code'],
      properties: {
        code: { type: 'string', description: 'Python script using bpy (configure_cycles_gpu, apply_material_preset, hex_to_rgba helpers are pre-injected).' },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_create_studio_scene',
    description: 'Bootstrap a studio-grade 3D scene with seamless cyclorama/transparent backdrop, 3-point softbox lighting, calibrated product camera, AgX color management, and Cycles GPU acceleration.',
    inputSchema: {
      type: 'object',
      properties: {
        clear_scene: { type: 'boolean', default: true },
        engine: { type: 'string', enum: ['CYCLES', 'BLENDER_EEVEE'], default: 'CYCLES' },
        backdrop: { type: 'string', enum: ['cyclorama', 'dark', 'light', 'transparent'], default: 'cyclorama' },
        backdrop_color: { type: 'string', description: 'HEX color e.g. #141418 or #F4F1EC' },
        samples: { type: 'integer', default: 64 },
        width: { type: 'integer', default: 1920 },
        height: { type: 'integer', default: 1080 },
        camera_lens: { type: 'number', default: 65 },
        camera_location: { type: 'array', items: { type: 'number' } },
        camera_target: { type: 'array', items: { type: 'number' } },
        use_dof: { type: 'boolean', default: false },
        fstop: { type: 'number', default: 4.0 },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_create_object',
    description: 'Create a 3D primitive (cube, sphere, ico_sphere, cylinder, cone, torus, plane, monkey, text_3d) with smooth shading, optional bevel/subsurf, and PBR material.',
    inputSchema: {
      type: 'object',
      required: ['primitive'],
      properties: {
        primitive: { type: 'string', enum: ['cube', 'sphere', 'ico_sphere', 'cylinder', 'cone', 'torus', 'plane', 'monkey', 'text_3d'] },
        name: { type: 'string' },
        text: { type: 'string', description: 'Text string when primitive="text_3d".' },
        location: { type: 'array', items: { type: 'number' } },
        rotation_deg: { type: 'array', items: { type: 'number' } },
        scale: { description: 'Number or [x,y,z] array.' },
        bevel: { type: 'number' },
        subsurf: { type: 'integer' },
        smooth: { type: 'boolean', default: true },
        material_preset: { type: 'string' },
        color: { type: 'string', description: 'HEX color e.g. #FF2A5F' },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_modify_object',
    description: 'Transform, rename, duplicate, delete, toggle smooth shading, or add modifiers (BEVEL, SUBSURF, SOLIDIFY, ARRAY, MIRROR, BOOLEAN) on an object.',
    inputSchema: {
      type: 'object',
      required: ['name'],
      properties: {
        name: { type: 'string' },
        action: { type: 'string', enum: ['transform', 'duplicate', 'delete'], default: 'transform' },
        new_name: { type: 'string' },
        location: { type: 'array', items: { type: 'number' } },
        rotation_deg: { type: 'array', items: { type: 'number' } },
        scale: {},
        smooth: { type: 'boolean' },
        add_modifier: { type: 'string' },
        modifier_params: { type: 'object' },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_set_material',
    description: 'Assign a studio Principled BSDF PBR material preset (matte, glossy, plastic, rubber, metallic, chrome, silver, gold, copper, glass, frosted_glass, velvet, emission, clay) or custom PBR/image texture.',
    inputSchema: {
      type: 'object',
      required: ['object_name'],
      properties: {
        object_name: { type: 'string' },
        material_name: { type: 'string' },
        preset: { type: 'string', default: 'glossy' },
        color: { type: 'string', description: 'HEX color e.g. #F4B942' },
        metallic: { type: 'number' },
        roughness: { type: 'number' },
        ior: { type: 'number' },
        transmission: { type: 'number' },
        coat: { type: 'number' },
        emission_color: { type: 'string' },
        emission_strength: { type: 'number' },
        image_texture_path: { type: 'string' },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_import_svg_3d',
    description: 'Import any vector .svg brand logo into Blender, extrude to 3D with chamfered bevel, center on floor, apply studio PBR materials, and optionally animate a 360-degree turntable.',
    inputSchema: {
      type: 'object',
      required: ['svg_path'],
      properties: {
        svg_path: { type: 'string' },
        name: { type: 'string', default: 'SVG_3D_Logo' },
        extrude: { type: 'number', default: 0.08 },
        bevel: { type: 'number', default: 0.012 },
        target_width: { type: 'number', default: 2.6 },
        stand_upright: { type: 'boolean', default: true },
        floor_z: { type: 'number', default: 0.02 },
        material_preset: { type: 'string' },
        color: { type: 'string' },
        auto_frame_camera: { type: 'boolean', default: false },
        turntable_frames: { type: 'integer', default: 0 },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_import_asset',
    description: 'Import a 3D asset (.glb, .gltf, .fbx, .obj, .stl, .usd, .blend) into Blender with optional floor-centering.',
    inputSchema: {
      type: 'object',
      required: ['filepath'],
      properties: {
        filepath: { type: 'string' },
        center_on_floor: { type: 'boolean', default: true },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_export_asset',
    description: 'Export current scene or selected objects to .glb, .gltf, .fbx, .obj, .stl, .usd, or .blend.',
    inputSchema: {
      type: 'object',
      required: ['filepath'],
      properties: {
        filepath: { type: 'string' },
        selected_only: { type: 'boolean', default: false },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_capture_viewport',
    description: 'Capture a fast visual PNG preview of the current Blender viewport/scene so you can visually inspect your 3D work with read_file.',
    inputSchema: {
      type: 'object',
      properties: {
        output_path: { type: 'string' },
        width: { type: 'integer', default: 960 },
        height: { type: 'integer', default: 540 },
        samples: { type: 'integer', default: 24 },
        engine: { type: 'string', enum: ['CYCLES', 'BLENDER_EEVEE'], default: 'CYCLES' },
        camera_location: { type: 'array', items: { type: 'number' } },
        camera_target: { type: 'array', items: { type: 'number' } },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_render_image',
    description: 'Render a production PNG/JPEG image using Cycles GPU (OptiX/CUDA/Metal + OpenImageDenoise) or EEVEE.',
    inputSchema: {
      type: 'object',
      required: ['output_path'],
      properties: {
        output_path: { type: 'string' },
        width: { type: 'integer', default: 1920 },
        height: { type: 'integer', default: 1080 },
        samples: { type: 'integer', default: 64 },
        engine: { type: 'string', enum: ['CYCLES', 'BLENDER_EEVEE'], default: 'CYCLES' },
        transparent: { type: 'boolean' },
        camera_location: { type: 'array', items: { type: 'number' } },
        camera_target: { type: 'array', items: { type: 'number' } },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_render_animation',
    description: 'Render a 3D animation sequence and encode a broadcast-ready H.264 yuv420p +faststart MP4 video.',
    inputSchema: {
      type: 'object',
      required: ['output_path'],
      properties: {
        output_path: { type: 'string' },
        frame_start: { type: 'integer', default: 1 },
        frame_end: { type: 'integer', default: 90 },
        fps: { type: 'integer', default: 30 },
        width: { type: 'integer', default: 1280 },
        height: { type: 'integer', default: 720 },
        samples: { type: 'integer', default: 32 },
        engine: { type: 'string', enum: ['CYCLES', 'BLENDER_EEVEE'], default: 'CYCLES' },
        ...MODE_PROP,
      },
    },
  },
  {
    name: 'blender_polyhaven_search',
    description: 'Search Poly Haven free CC0 studio HDRIs, PBR textures, and 3D models (no API key required).',
    inputSchema: {
      type: 'object',
      properties: {
        type: { type: 'string', enum: ['hdris', 'textures', 'models'], default: 'hdris' },
        query: { type: 'string', description: 'Search keywords e.g. studio, softbox, sunset, indoor' },
        limit: { type: 'integer', default: 10 },
      },
    },
  },
  {
    name: 'blender_polyhaven_apply_hdri',
    description: 'Download a free CC0 Poly Haven studio HDRI (cached locally in ~/.blender-studio-mcp/polyhaven or BLENDER_ASSETS_DIR) and apply it to Blender World lighting.',
    inputSchema: {
      type: 'object',
      required: ['asset_id'],
      properties: {
        asset_id: { type: 'string' },
        resolution: { type: 'string', enum: ['1k', '2k', '4k'], default: '2k' },
        strength: { type: 'number', default: 1.0 },
        rotation_deg: { type: 'number', default: 0.0 },
        ...MODE_PROP,
      },
    },
  },
];

async function callTool(name, args = {}) {
  switch (name) {
    case 'blender_ping': {
      const liveUp = await isLivePortOpen();
      if (args.mode === 'headless') return runHeadlessCommand('ping', args);
      if (liveUp) {
        const r = await sendLiveCommand('ping', args);
        r.live_bridge_connected = true;
        return r;
      }
      const r = await runHeadlessCommand('ping', args);
      r.live_bridge_connected = false;
      r.note = 'Blender GUI is closed — headless mode is ready and working (call blender_launch_gui anytime for live viewport).';
      return r;
    }
    case 'blender_launch_gui': return launchBlenderGui(args);
    case 'blender_get_scene_info': return executeBlender('get_scene_info', args);
    case 'blender_get_object_info': return executeBlender('get_object_info', args);
    case 'blender_execute_python': return executeBlender('execute_python', args);
    case 'blender_create_studio_scene': return executeBlender('create_studio_scene', args);
    case 'blender_create_object': return executeBlender('create_object', args);
    case 'blender_modify_object': return executeBlender('modify_object', args);
    case 'blender_set_material': return executeBlender('set_material', args);
    case 'blender_import_svg_3d': return executeBlender('import_svg_3d', args);
    case 'blender_import_asset': return executeBlender('import_asset', args);
    case 'blender_export_asset': return executeBlender('export_asset', args);
    case 'blender_capture_viewport': return executeBlender('capture_viewport', args);
    case 'blender_render_image': return executeBlender('render_image', args);
    case 'blender_render_animation': return executeBlender('render_animation', args);
    case 'blender_polyhaven_search': return polyhavenSearch(args);
    case 'blender_polyhaven_apply_hdri': return polyhavenApplyHdri(args);
    default:
      return { ok: false, error: `Unknown tool: ${name}` };
  }
}

function writeMsg(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}

async function handleRequest(msg) {
  const { id, method, params } = msg;
  if (method === 'notifications/initialized' || id === undefined) return;

  try {
    if (method === 'initialize') {
      writeMsg({
        jsonrpc: '2.0',
        id,
        result: {
          protocolVersion: params?.protocolVersion || '2024-11-05',
          capabilities: { tools: {} },
          serverInfo: { name: 'blender-studio-mcp', version: '1.0.0' },
        },
      });
      return;
    }
    if (method === 'ping') {
      writeMsg({ jsonrpc: '2.0', id, result: {} });
      return;
    }
    if (method === 'tools/list') {
      writeMsg({ jsonrpc: '2.0', id, result: { tools: TOOLS } });
      return;
    }
    if (method === 'resources/list') {
      writeMsg({ jsonrpc: '2.0', id, result: { resources: [] } });
      return;
    }
    if (method === 'prompts/list') {
      writeMsg({ jsonrpc: '2.0', id, result: { prompts: [] } });
      return;
    }
    if (method === 'tools/call') {
      const toolName = params?.name;
      const toolArgs = params?.arguments || {};
      const result = await callTool(toolName, toolArgs);
      writeMsg({
        jsonrpc: '2.0',
        id,
        result: {
          content: [{ type: 'text', text: JSON.stringify(result, null, 2) }],
          isError: result?.ok === false,
        },
      });
      return;
    }
    writeMsg({ jsonrpc: '2.0', id, error: { code: -32601, message: `Method not found: ${method}` } });
  } catch (err) {
    writeMsg({ jsonrpc: '2.0', id, error: { code: -32000, message: err?.message || String(err) } });
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on('line', (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  try {
    const msg = JSON.parse(trimmed);
    handleRequest(msg);
  } catch (err) {
    process.stderr.write(`[blender-mcp] JSON parse error: ${err?.message}\n`);
  }
});
