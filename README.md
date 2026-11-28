# Blender Studio MCP (`blender-studio-mcp`)

[![blender-studio-mcp MCP server](https://glama.ai/mcp/servers/bostudioserv-alt/blender-studio-mcp/badges/score.svg)](https://glama.ai/mcp/servers/bostudioserv-alt/blender-studio-mcp) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

Zero-dependency **Dual-Mode** Model Context Protocol (MCP) server connecting **Claude Code**, **Claude Desktop**, and any MCP client to **Blender 4.2+ / 5.x**.

## Why Dual-Mode?

Most Blender MCP bridges fail the moment Blender's GUI isn't open. `blender-studio-mcp` seamlessly supports **both** execution paths through one unified engine (`blender_ops.py`):

- **Live GUI Mode (`127.0.0.1:9876`)**: When Blender is open with the bundled addon enabled, commands execute on Blender's main thread in real time so you watch scenes build live in the 3D viewport.
- **Automatic Headless Mode (`blender --background`)**: When Blender GUI is closed (or `mode="headless"` / `blend_file` is passed), the server automatically invokes background Blender so CI pipelines, batch renders, and AI agents never block.

Zero npm runtime dependencies — pure Node.js standard library JSON-RPC 2.0 over `stdio`.

## Tools (17)

| Tool | Description |
| :--- | :--- |
| `blender_ping` | Inspect Blender version, Cycles GPU backend (OptiX/CUDA/HIP/OneAPI/Metal/CPU), and Live GUI connection status. |
| `blender_launch_gui` | Launch interactive Blender GUI detached so exiting MCP never closes your window. |
| `blender_get_scene_info` | List objects, transforms, dimensions, cameras, lights, materials, render engine, and frame range. |
| `blender_get_object_info` | Detailed transforms, world bounding box, vertex/polygon counts, modifiers, and materials for one object. |
| `blender_execute_python` | Run custom `bpy` scripts in Live or Headless mode with pre-injected studio helpers (`configure_cycles_gpu`, `apply_material_preset`, `hex_to_rgba`). |
| `blender_create_studio_scene` | Bootstrap a cyclorama/dark/light/transparent studio stage with 3-point softbox lighting, calibrated camera, AgX color management, and Cycles GPU. |
| `blender_create_object` | Create primitives (`cube`, `sphere`, `ico_sphere`, `cylinder`, `cone`, `torus`, `plane`, `monkey`, `text_3d`) with bevel/subsurf and PBR materials. |
| `blender_modify_object` | Transform, rename, duplicate, delete, toggle smooth shading, or add modifiers (`BEVEL`, `SUBSURF`, `SOLIDIFY`, `ARRAY`, `MIRROR`, `BOOLEAN`). |
| `blender_set_material` | Apply 14 Principled BSDF studio presets (`matte`, `glossy`, `plastic`, `rubber`, `metallic`, `chrome`, `silver`, `gold`, `copper`, `glass`, `frosted_glass`, `velvet`, `emission`, `clay`) or image textures. |
| `blender_import_svg_3d` | Import vector `.svg` brand logos, extrude to 3D with chamfered bevels, center on floor, apply PBR materials, and optionally keyframe a 360° turntable. |
| `blender_import_asset` | Import `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.usd`, or `.blend` assets with optional floor-centering. |
| `blender_export_asset` | Export the scene or selection to `.glb`, `.gltf`, `.fbx`, `.obj`, `.stl`, `.usd`, or `.blend`. |
| `blender_capture_viewport` | Capture fast visual PNG previews for agent visual QA loops. |
| `blender_render_image` | Render production PNG/JPEG frames with Cycles GPU + OpenImageDenoise or EEVEE. |
| `blender_render_animation` | Render animation sequences and encode broadcast-ready H.264 `yuv420p` `+faststart` MP4. |
| `blender_polyhaven_search` | Search free CC0 Poly Haven HDRIs, PBR textures, and 3D models (no API key required). |
| `blender_polyhaven_apply_hdri` | Download, locally cache, and wire a CC0 Poly Haven HDRI into Blender World lighting. |

## Quick Start

### 1. Clone
```bash
git clone https://github.com/bostudioserv-alt/blender-studio-mcp.git
cd blender-studio-mcp
npm test
```

### 2. Connect to Claude Code
```bash
claude mcp add blender-studio -- node /absolute/path/to/blender-studio-mcp/server.mjs
```

### 3. Connect to Claude Desktop
Add to `claude_desktop_config.json`:
```json
{
  "mcpServers": {
    "blender-studio": {
      "command": "node",
      "args": ["/absolute/path/to/blender-studio-mcp/server.mjs"],
      "env": {
        "BLENDER_PATH": "/path/to/blender"
      }
    }
  }
}
```

### 4. Optional: Enable Live GUI Addon
1. In Blender, go to **Edit → Preferences → Add-ons → Install from Disk** and select `addon/blender_mcp_addon.py`.
2. Set `BLENDER_MCP_OPS_DIR=/absolute/path/to/blender-studio-mcp` (or copy `blender_ops.py` next to the addon).
3. Enable **Blender Studio MCP Bridge** — it listens on `127.0.0.1:9876` and exposes a sidebar control panel under **View3D → N → Studio MCP**.

## Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `BLENDER_PATH` | Auto-detected | Path to your `blender` executable. |
| `BLENDER_MCP_PORT` | `9876` | Local TCP port for Live GUI bridge. |
| `BLENDER_ASSETS_DIR` | `~/.blender-studio-mcp/polyhaven` | Local cache directory for downloaded CC0 Poly Haven HDRIs. |

## Companion Creative Studio MCP Servers
- [`google-ai-studio-mcp`](https://github.com/bostudioserv-alt/google-ai-studio-mcp) — 12-tool MCP server for Google AI Studio (multimodal chat, Arabic/English TTS, image/video/music, transcription).
- [`facebook-mcp`](https://github.com/bostudioserv-alt/facebook-mcp) — 11-tool MCP server for Facebook Page auditing, asset harvesting, and Official Meta Graph API publishing.
- [`sandboxed-photoshop-mcp`](https://github.com/bostudioserv-alt/sandboxed-photoshop-mcp) — Sandboxie-Plus isolated Photoshop MCP bridge + automated Design QA Gate.

## License
MIT
