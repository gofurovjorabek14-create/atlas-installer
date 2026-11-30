# src/installer/content/

What gets installed: `[Languages]` and `[Tasks]` (`languages_tasks.iss`), the `[Files]` rule with its Excludes list (`files.iss`).
Depends on `setup/defines.iss` (`{#Src}`). The Excludes list is the second guard after `atlas_installer` against keys and run traces.
