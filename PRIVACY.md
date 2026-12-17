# Working with local data

The bundled Python commands read local inputs. They do not make network requests, install packages, execute node code, or send telemetry. They write standard output and create files only when an output path is requested. A GitHub Actions run processes its inputs on the configured runner.

Reports may include package names, node IDs, file paths, and field names. Review them before sharing. Keep credentials, private URLs, personal media, signing material and raw environment logs out of public reports.

The assistant hosting this skill processes prompts and tool output under its own settings. Installing a plugin from GitHub contacts GitHub. Live workflow tests, downloads, and publication are separate operations outside the checker.
