# Local trust boundary

Only run code, scripts, saves and databases you trust. A local mod or native extension can run code with your account's privileges. Use an ordinary Windows user. Memory limits and temporary directories help contain resource use, but do not make a sandbox.

- Start with a clean source checkout. Do not use prefilled runs, .venv or setup.local.json from another person. Build and queue caches are private to the current user. A digest in the same directory is not proof of authorship.
- Avoid shared writable directories, cloud-synced folders, network paths, links and the live Mods directory. Keep the installation and active profile separate from test outputs.
- The worker uses local TCP for peer tests. Do not open firewall ports or connect it to a public lobby.
- Never publish runs, raw crash dumps, entire logs, player identifiers, local paths, game archives or assets. Use a synthetic example and a redacted error for bug reports.
- On version mismatch stop. Do not disable integrity checks, alter the game installation or replace expected hashes. Recheck support against the exact build before testing again.

For suspected security or rights issues use private reporting if available or the maintainer's GitHub profile contact options. Do not post sensitive reports in public issues.
