# cadwatch

Watch an AI agent (or yourself) build 3D CAD models from code, live, then replay how the model grew, step by step, with the code diff and the agent's notes for each step.

Works with code-CAD tools such as build123d, CadQuery and OpenSCAD. Local-first; nothing leaves your machine.

> **Status:** early, being built. The shared design lives in [`CONTRACT.md`](CONTRACT.md); the build briefs for the UI and the backend are in [`prompts/`](prompts/).

## Layout

- `src/`: Python package (CLI, watcher, build runner, snapshot store, local server)
- `web/`: browser UI (three.js viewer, timeline, diffs, notes)
- `CONTRACT.md`: the API and data contract both sides implement

## License

MIT
