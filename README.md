# skill-ctl (`skctl`)

<p align="center">
  <img src="assets/skill-ctl.webp" alt="Hadisd/skill-ctl in 15 seconds" width="100%">
</p>

**Store skills once. Use them where they fit.**

`skctl` groups AI agent skills into named presets and applies them to projects. It uses [`npx skills`](https://skills.sh) for installation and updates.

Use it to:

- Apply the same skill set to multiple projects.
- Search installed skills by name or description.
- Remove only the skills created by a preset.
- Back up presets and restore them on another machine.
- Record a project's selected skills in `skills-applied.json`.

```text
              WITHOUT SKCTL

  Frontend App A             Frontend App B

  install React skills       install React skills
  install UI design          install UI design
  install accessibility      install accessibility
  install testing            install testing

  repeated setup ─────────────────────────▶


                WITH SKCTL

  [ react ] [ ui ] [ a11y ] [ testing ]
                    │
                    ▼
             ┌──────────────┐
             │   frontend   │
             │    preset    │
             └──────┬───────┘
                    │
        skctl apply frontend
              ┌─────┴─────┐
              ▼           ▼
      Frontend App A  Frontend App B

  improve the frontend preset once
                    │
                    ▼
  skctl apply --resync (or --symlink for live links)
```

## Install

You need Python 3.10 or later and Node.js.

For interactive pickers and Markdown previews, install a recent [`fzf`](https://github.com/junegunn/fzf) with `--id-nth` support and [`bat`](https://github.com/sharkdp/bat). Without `fzf`, `skctl` falls back to numbered prompts; without `bat`, previews use plain `cat`.

```bash
git clone https://github.com/Hadisd/skill-ctl.git
cd skill-ctl
python3 -m pip install --user .
```

If you have [`uv`](https://docs.astral.sh/uv/) installed, use its isolated tool environment instead:

```bash
uv tool install .
```

`pipx install .` is another isolated-install option. If `skctl` is not found after the user install, add `~/.local/bin` to your `PATH`.

On Windows, run the same commands in PowerShell. If Windows blocks symlink creation, `skctl apply` copies the skill directories instead.

Install directly from GitHub instead of cloning first:

```bash
python3 -m pip install --user git+https://github.com/Hadisd/skill-ctl
```

With uv: `uv tool install git+https://github.com/Hadisd/skill-ctl`.

Check the installation:

```bash
skctl --help
```

If you installed the tool with `uv`, reinstall it after changing the source:

```bash
uv tool install --reinstall .
```

## Updating skctl itself

```bash
skctl self-update
skctl self-update --check
skctl self-update --yes
```

`skctl update` updates managed skills, while `skctl self-update` updates the CLI.

## Quick start

Add skills to a preset:

```bash
skctl add vercel-labs/agent-skills@vercel-optimize --preset
skctl add vercel-labs/agent-skills --skill web-design-guidelines -y --preset frontend
skctl add --preset frontend          # choose from installed skills
```

A bare `--preset` uses `default_preset` from `~/.skill-ctl/config.yaml`. Preset installs always use shared storage; `--agent` selects agents for direct project/global installs or when applying a preset.

Apply skills to a project or globally:

```bash
skctl apply                            # choose destination (project or global), preset, and skills
skctl apply my-preset                  # apply preset to current project
skctl apply my-preset -g               # apply preset globally (~/.agents/skills, ~/.claude/skills, ...)
skctl apply frontend -s web-design-guidelines # apply selected skills without a prompt
skctl apply my-preset --pick           # choose skills in fzf
skctl apply my-preset --agent cursor
skctl apply my-preset --symlink        # symlink directly into ~/.skill-ctl/presets
skctl apply my-preset --copy           # force copy mode (default)
skctl apply my-preset --dry-run        # preview without changing the project
```

Remove applied skills:

```bash
skctl unapply my-preset
skctl unapply my-preset -g  # remove preset skills from global agent folders
skctl unapply              # use the project record or the default preset
skctl rm                   # choose installed skills to remove
```

## Commands

| Command | Description |
|---|---|
| `skctl add [<pkg>] --preset [name]` | Add a package, or choose from installed skills |
| `skctl add <pkg> -p [path]` | Install directly into a project |
| `skctl add <pkg> -g` | Install globally |
| `skctl apply [preset]` | Choose interactively (project or global), or apply a named preset |
| `skctl apply [preset] -g` | Apply a preset globally (~/.agents/skills, ~/.claude/skills, ...) |
| `skctl apply [preset] -s a,b` | Apply named skills without prompting |
| `skctl apply [preset] --pick` | Choose skills in fzf |
| `skctl apply --all-presets` | Choose from every preset |
| `skctl apply --resync` | Reapply the skills recorded by the project |
| `skctl apply [preset] --symlink` | Symlink directly into `~/.skill-ctl/presets` instead of copying |
| `skctl apply [preset] --npx` | Install through `npx skills` instead of copying/linking |
| `skctl apply [preset] --dry-run` | Preview copies, links, replacements, and npx commands without writing |
| `skctl unapply [preset] [-g]` | Remove a preset's skills from a project or globally |
| `skctl diff [preset] [--skill <name>] [--patch] [--stat] [--json]` | Show differences between project skills and a preset |
| `skctl presets` | Browse presets with fzf, or list them when fzf is unavailable. Enter opens selected preset(s) in search; Tab selects; Alt-N creates, Alt-Y clones, Alt-M merges, Alt-R renames, Alt-X deletes, and Alt-E exports. |
| `skctl presets list` | List presets, skill counts, and applied project counts |
| `skctl presets applied` | Show every project and the presets applied to it |
| `skctl presets diff <preset1> <preset2>` | Compare skills and files between two presets |
| `skctl presets rename <old> <new>` | Rename a preset and update project records |
| `skctl status [-p <path>\|-g\|-a\|-v\|--json]` | Show comprehensive skill, preset, and agent directory status |
| `skctl presets create <name> [--from <path>]` | Create a preset, optionally copying direct skills from a path |
| `skctl presets edit <name> [--add <skill>] [--remove <skill>]` | Interactively add, remove, and toggle skills in a preset |
| `skctl presets clone <source> <name>` | Copy a preset into an independent new preset |
| `skctl presets combine <name> <preset> <preset> [...]` | Copy several presets' skills into one flat preset |
| `skctl presets history <name>` | Show a preset's clone or combine origin |
| `skctl presets delete <name>` | Delete a preset |
| `skctl presets export <name>` | Export one preset to a portable archive |
| `skctl presets import <archive\|owner/repo>` | Preview and import a portable preset archive or GitHub preset |
| `skctl list [--preset <name>\|-g]` | List project, preset, or global skills |
| `skctl info <skill> [--preset <name>\|-g\|--json]` | Show details, files, and installation status of a skill |
| `skctl search [query]` | Interactively search and apply preset and global skills |
| `skctl search [query] --preset <name>` | Search one preset |
| `skctl search [query] --global` | Search configured global folders |
| `skctl search [query] --applied` | Show skills available to the current project |
| `skctl search [query] --json` | Print full results as JSON |
| `skctl remove [skill] [--preset <name>]` | Remove a skill or open the removal picker |
| `skctl update [skill]` | Update project skills (`--prune` or `--keep-deleted` handles upstream deletions) |
| `skctl update --preset <name>` | Update a preset (`--prune` or `--keep-deleted`) |
| `skctl update --all` | Update every preset with source metadata |
| `skctl update -g` | Update global skills |
| `skctl self-update [--check\|--yes]` | Update the skctl CLI from its latest release |
| `skctl version` | Print the installed skctl version (also `--version`, `-V`) |
| `skctl doctor [--global\|-g] [--all] [--fix]` | Find or remove broken preset and global agent links |
| `skctl backup [push\|pull\|status]` | Manage preset backups |

| `skctl sync [status] [--dry-run]` | Merge and exchange preset changes between devices |
| `skctl config [show\|path\|edit\|reset]` | Manage configuration |
| `skctl completion fish\|bash\|zsh\|powershell` | Print shell completion code |

Aliases: `preset` means `presets`, `rm` means `remove`, and `restore` means `backup pull`. Legacy `sync push`, `sync pull`, and `sync init` still run the corresponding backup actions.

## Preset storage

Each preset is a `skills.sh` workspace under `~/.skill-ctl/presets/`:

```text
~/.skill-ctl/presets/
├── default/
│   ├── skills-lock.json
│   └── .agents/skills/
└── my-preset/
    ├── skills-lock.json
    └── .agents/skills/
```

Preset installs use the shared `.agents/skills` folder. Choose Claude, Cursor, or
another agent when applying the preset with `skctl apply <name> --agent <agent>`.
Successful installs and updates, and backup commits, remove redundant agent links
and exact copies from preset storage. Unique files, different skill versions, and
legacy paths still referenced by recorded projects stay intact. Reapply those
projects with `skctl apply --resync` before removing their legacy paths.

Clone a preset to make an independent starting point, or combine several
presets into one flat skill bundle. Combining keeps the first selected version
when skill names overlap; an interactive terminal lets you choose instead.

```bash
skctl presets clone frontend frontend-next
skctl presets combine dev frontend backend testing --dry-run
skctl presets combine dev frontend backend testing
skctl presets history dev
skctl presets create project-skills --from .
```

`create --from` copies direct skill folders containing `SKILL.md`. Point it at a
skill root, an agent directory such as `.agents`, or a project root; project
roots scan `.agents/skills` and `.claude/skills`. Sources are never moved or
linked.

### Editing presets

Use `skctl presets edit <name>` to modify an existing preset interactively or via CLI flags:

```bash
skctl presets edit frontend                            # open interactive menu (add, remove, search, dual-list toggle)
skctl presets edit frontend --add react,nextjs         # add skills from local presets/global
skctl presets edit frontend --remove old-tool          # remove skills from preset
```

Interactive options include:
1. Adding installed skills from other presets or global agent folders.
2. Searching and installing remote skills from `skills.sh`.
3. Selecting skills to remove.
4. Dual-list sync/toggle picker (visual keep/add/remove).

## Status & inspection

`skctl status` provides a live view of applied presets, on-disk agent directories, and skill health:

```bash
skctl status                                           # inspect current project
skctl status -g                                        # inspect global agent directories (~/.agents, ~/.claude, ...)
skctl status -a                                        # show applied presets across all recorded projects
skctl status -v                                        # verbose breakdown of individual skill links and origins
skctl status --json                                    # output full status as JSON
```

The status output verifies:
- **Applied Presets:** lists active vs missing preset links (`✓ active`, `! missing`).
- **Active Agent Directories:** detects `.agents/skills`, `.claude/skills`, `.cursor/skills`, etc., indicating whether skills are symlinked to a preset, copies, or standalone.
- **Global Overview:** summarizes active global skills when checking a local project.

Run `skctl` without a subcommand to see the storage path, detected agents, preset counts, and a short command guide.

## Configuration

Open the configuration file with:

```bash
skctl config edit
```

Common settings:

```yaml
default_destination: prompt
default_preset: default

apply_targets:
  - ".agents/skills"
  - ".claude/skills"

apply_mode: copy
# Example: default_agents: ["universal", "claude-code", "hermes"]
default_agents: []

prompts:
  ask_destination: true
  ask_apply: true
  picker: auto
  preset_picker_threshold: 10
  ask_add_after_create: true

global_skill_dirs:
  # Add custom shared-skill folders here, for example "~/skill-share".
  - "~/.agents/skills"
  - "~/.claude/skills"
  - "~/.codex/skills"
  - "~/.cursor/skills"
  - "~/.codeium/windsurf/skills"
  - "~/.hermes/skills"

# Example: custom_agents: { hermes: ".hermes/skills", myagent: ".myagent/skills" }
custom_agents: {}

# Remote search catalogs (queried concurrently for remote searches)
search_remotes:
  - skills.sh
  - skillsmp

# Minimum relevance score (0.0-1.0) for remote results (default: 0.2)
search_min_relevance: 0.2

backup:
  auto_push: false

npx:
  patch_scope_prompt: true
  pass_github_token: false
```

`npx.pass_github_token` hands your `gh auth token` to `npx skills` to avoid GitHub's unauthenticated rate limit. It is off by default because `npx skills` is an unpinned npm package and the token usually has broad scopes. A `GITHUB_TOKEN` or `GH_TOKEN` already in your environment is always passed through.

`global_skill_dirs` controls which global folders appear in search results and the preset creation picker. You may add absolute paths or paths beginning with `~`. Missing folders are ignored.

`search_remotes` controls which remote registries are queried during remote searches (`skills.sh`, `skillsmp`).

`search_min_relevance` controls the minimum relevance score (0.0 to 1.0) a remote skill must have to appear in search results (defaults to `0.2`).

## Search

`skctl search` provides unified discovery across your installed presets, global folders, and remote skill catalogs (including **`skills.sh`** and **`SkillsMP` / skillsmp.com**). Multi-remote searches run concurrently with automatic deduplication, GitHub star counts, and install statistics. Matching skills open in an interactive picker with syntax-highlighted previews.

```bash
skctl search                            # browse local skills with fzf
skctl search typescript                 # search local presets and all configured remotes
skctl search react --preset frontend    # search and install/apply into a preset
skctl search --remote                   # query all remote catalogs (skills.sh + skillsmp)
skctl search react --remote skillsmp    # query only SkillsMP (skillsmp.com)
skctl search react --remote skills.sh   # query only skills.sh
skctl search --local                    # only search local presets and global folders
skctl search --applied                  # only show skills already applied to project
skctl search --global                   # search only global skill folders
skctl search --json                     # output local matches as JSON
skctl search react --remote --json      # query remotes and output as JSON
skctl search --npx                      # use npx skills' own interactive finder
```

Every word in the query must match either the skill name or its description. Names support substring and subsequence matching. Descriptions support substring matching only. Exact name matches rank before fuzzy name matches and description matches.

The table marks project skills with `✓` and labels global skills as `global`. A skill without readable frontmatter remains searchable by its folder name.

`skctl search` always opens fzf. A query is entered into fzf for you, so you can refine it or clear it to browse everything. `--json` prints the matching records instead.

### fzf picker

Use `--pick` or `-i` to open fzf. The controls are:

- Type to filter.
- Press `Tab` to select multiple skills.
- Press `ctrl-a` to select every visible result.
- Press `ctrl-d` to clear the selection.
- Press `Enter` to apply / install selected skills to the current project.
- Press `Alt-P` to add selected skills directly to an existing or new preset (prompts for preset if not specified).
- Press `Alt-G` to install / apply selected skills globally (`~/.agents/skills`, etc.).
- Press `Esc` to cancel.

The preview pane displays `SKILL.md`. It uses `bat`, `batcat`, `glow`, or `cat`, in that order. The `bat` preview wraps to the pane width and collapses repeated blank lines.

The location column is dim magenta. Descriptions are dim. Selecting a global result does not apply it again because it is already available globally.

Result columns stay aligned while typing, even when a match is far into a description. Text that does not fit remains available in the preview pane.

Matches in the Skill column appear first. Other matches follow, with fzf's relevance order within each group.

In remote search results:
- `Alt-P` installs the selected remote skills into a preset.
- `Alt-G` installs the selected remote skills globally.
- `Alt-A` opens `npx skills`' picker for the highlighted repository.
- `Alt-C` replaces the search query with that repository name.

Without fzf, `skctl` uses a numbered prompt. Set the picker explicitly if needed:

```yaml
prompts:
  picker: auto     # use fzf when available on a terminal
  # picker: fzf
  # picker: numbers
```

## Creating presets from installed skills

After `skctl presets create <name>`, clone, or combine, an interactive terminal asks what to do next:

```text
1) Pick from installed presets or global folders
2) Find on skills.sh
3) No, Done
```

In a script or non-interactive terminal, it creates the preset without asking.

Skills copied from another preset remain independent of that preset. Global skills recorded in `~/.agents/.skill-lock.json` are reinstalled through `npx skills`, which writes update metadata into the new preset. Skills without global update metadata are copied, and `skctl` prints a warning.

Use the same picker with an existing preset:

```bash
skctl add --preset frontend
```

The picker excludes skills already present in the target preset.

## Hand-authored presets

A preset may contain your own skills directly. Each skill needs a `SKILL.md`; no `.agents`, `.claude`, or `skills-lock.json` file is required.

```text
~/.skill-ctl/presets/my-skills/
  frontend-helper/
    SKILL.md
  release-checklist/
    SKILL.md
```

`skctl apply my-skills` installs these folders into the project's configured agent targets. `skills-lock.json` is only needed for skills installed through `npx skills` and later updates.

## Applying presets

The default mode (`apply_mode: copy`) writes one canonical copy of each skill into `.agents/skills/<skill>` (or the first configured target) and creates workspace-internal relative symlinks (such as `.claude/skills/<skill> -> ../../.agents/skills/<skill>`) for secondary agent directories. Keeping every file and symlink inside the project ensures workspace-sandboxed agents (such as Antigravity) discover them while avoiding duplicate files across agent folders. On Windows without symlink privileges, secondary targets fall back to copies automatically.

Pass `--symlink` (or set `apply_mode: symlink` in `config.yaml`) to symlink directly into `~/.skill-ctl/presets` instead so projects receive preset updates without running `skctl apply --resync`.

Use `--force` to replace an existing directory that `skctl` does not own. Without `--force`, `apply` and `apply --resync` preserve unowned real files and directories as well as copies you have edited, and name each one they keep. Unedited copies are refreshed when the preset changes.

Copy ownership and a fingerprint of each copy are recorded per destination.
Copies recorded by older versions without this information require `--force`
for their first refresh if they differ from the preset.

Use `--dry-run` before applying when you want to inspect the planned copies,
links, replacements, or protected existing directories. It does not create
project files, update records, or run `npx skills`.

`--npx` delegates installation and skill selection to `npx skills`. It writes `skills-lock.json` and copies the selected skills. After installation, `skctl` records the directories and skills that appeared.

When `npx skills` installs into an unknown agent directory such as `.goose/skills`, `skctl` discovers that directory before recording the result.

## Project records

`apply` writes `skills-applied.json` in the project:

```json
{
  "version": 1,
  "presets": {
    "latex-paper": {
      "copies": [".agents/skills/drawio", ".agents/skills/latex-paper-en"],
      "digests": {".agents/skills/drawio": "9f2c…", ".agents/skills/latex-paper-en": "41ab…"},
      "internal_links": [".claude/skills/drawio", ".claude/skills/latex-paper-en"],
      "mode": "copy",
      "skills": ["drawio", "latex-paper-en"],
      "targets": [".agents/skills", ".claude/skills"]
    }
  }
}
```

Commit this file if teammates should reproduce the same selection. They can run:

```bash
skctl apply --resync
```

The project record is separate from `skills-lock.json`. The upstream file stores package sources. The `skctl` record stores the preset name, selected skills, target directories, and installation mode.

Repeated applications merge their skill and target lists. If an operation cannot place a skill, the record does not claim it. An incomplete `unapply` keeps the names of any copies or unrelated directories left in place.

Filtered `unapply` preserves each remaining skill's destinations (promoting a surviving internal symlink to a real copy if the canonical folder is detached), so resync restores that selection without reapplying removed skills or agent targets.

`skctl` also indexes project records in `~/.skill-ctl/applied.json`. This index lets `doctor --all` and `presets delete` find affected projects. A cloned project adds itself to the index the first time `skctl` reads its record.

## Removing presets

`unapply` removes preset symlinks and unmodified copies (along with their internal secondary symlinks). It leaves same-named skills installed by another method untouched. If you edited a copied skill or its preset was deleted, `unapply` skips it until you pass `--force`. Generated files such as `__pycache__` do not count as edits.

Without `--agent`, `unapply` checks every known agent directory, directories discovered in the project, and directories stored in the project record. It removes empty agent directories and stale entries from `skills-lock.json`.

Deleting a preset may leave dangling links in projects using `--symlink`. `presets delete` lists affected projects. Clean them with:

```bash
skctl doctor --all --fix
```

Copied skills whose preset was deleted require `skctl unapply <preset> --force` because `skctl` can no longer verify they are unmodified.

Renaming a preset updates links in recorded projects and global agent folders,
including relative links and custom agent targets.

To remove skills from the preset itself, omit the skill name to open fzf:

```bash
skctl remove --preset frontend
skctl remove web-design-guidelines --preset frontend
```

The interactive command asks for confirmation after selection. Pass `-y` to skip it.

## Updating skills

```bash
skctl update
skctl update tdd
skctl update --preset frontend
skctl update --all
skctl update -g
skctl update --preset feynman --keep-deleted
skctl update --preset feynman --prune
```

When an upstream Git repository deletes or renames skills that you installed, `skctl update` detects them. Use:
- `--keep-deleted`: Keeps your local files intact in the preset and decouples them from `skills-lock.json` so update warnings cease.
- `--prune`: Automatically deletes local skill folders and removes them from `skills-lock.json`.
- In interactive terminal mode without flags, `skctl update` will prompt you to choose between keeping, pruning, or skipping.

A preset needs `skills-lock.json` before it can update. `--all` skips older presets without one and names them in its output. Re-add old preset skills through `skctl add <pkg> --preset <name>` if the lock file is missing.

## Backups

`skctl backup` stores `~/.skill-ctl`'s preset files in a Git repository. `config.yaml` (per-machine preferences) and `applied.json` (this machine's absolute project paths) stay local, since restoring them on another machine would fight its own setup. Pass `--config` to `skctl backup push` to include `config.yaml` anyway; `applied.json` never syncs.

Initialize a backup:

```bash
skctl backup init --repo <owner/name>
```

Use an existing repository URL, or pass a bare name and let the `gh` CLI create a private repository.

```bash
skctl backup
skctl backup -g            # also include global skills (~/.agents/skills)
skctl backup -m "add latex preset"
skctl backup status
```

Restore on another machine:

```bash
skctl restore --repo <owner/name>
skctl restore -g           # also restore global skills into ~/.agents/skills
```

The backup contains skill files, not only lock files. Anyone with access to the repository can read those skills. Keep the repository private if the skills are private.

Preview a restore before it writes files:

```bash
skctl backup pull --dry-run
```

If a push is rejected because the remote has commits from another machine you don't have locally, `skctl backup pull` is the usual fix. When this machine's presets are the ones you actually want to keep, force-push over the remote instead:

```bash
skctl backup push --force
```

`backup -g` uploads only the global skills this device added, edited, or deleted. Skills from another device that you have not installed here stay in the backup. If a skill changed both here and in the backup, the push stops and lists it; `backup push -g --force` keeps this device's copy.

Skills that `apply -g` copied from a preset are not uploaded as global skills, because the preset itself is backed up. If you edited such a copy, `skctl` names it so you can move the edit into the preset. Restoring keeps these copies unless you pass `--force`.

`backup pull` replaces a fresh local `~/.skill-ctl` after confirmation. It stops if the local repository has commits missing from the remote.

`backup pull -g` asks before it replaces or deletes global skills with changes the backup does not hold. Pass `--yes` to discard those changes without asking.

## Sharing one preset

Exporting writes the preset's files, `skills-lock.json`, and a manifest with its skill list and source metadata. Imports always show their file changes first. An existing preset needs `--replace`, or `--rename` to keep both copies.

```bash
skctl presets export frontend --output frontend.skctl-preset.zip
skctl presets import frontend.skctl-preset.zip --dry-run
skctl presets import frontend.skctl-preset.zip --rename frontend-copy
```

Import public presets from a GitHub backup repository. Without `--preset`, an
interactive `fzf` picker lists the repository's presets with their skills and
files in the preview pane. Its keys match the other pickers: `Tab` selects,
`Ctrl-A` selects all visible presets, `Ctrl-D` clears the selection, and
`Enter` imports.

```bash
skctl presets import owner/repo
skctl presets import owner/repo --preset frontend
skctl presets import owner/repo --preset frontend --preset research
skctl presets import owner/repo --preset frontend --rename community-frontend
skctl presets import owner/repo --preset frontend --dry-run
```

The repository must contain presets under `presets/<name>/`. Imports add to
your existing presets. A name conflict requires `--rename` or `--replace`.

Enable automatic pushes after commands that change a preset:

```yaml
backup:
  auto_push: true
```

A failed automatic push prints a warning and does not undo the local command.

## Sync between devices

Connect each device to the same backup repository, then sync:

```bash
skctl backup init --repo owner/skill-ctl-presets
skctl sync
skctl sync -g              # also sync global skills (~/.agents/skills)
skctl sync --dry-run       # fetch and preview incoming and outgoing changes
skctl sync status          # fetch and report current sync state
skctl sync -m "add testing skills"
```

`sync` commits local preset changes, fetches the backup, merges compatible
changes, and pushes the combined result. Run it on the other device to receive
those changes. An empty backup is populated from local presets; a fresh device
receives the backup and keeps any compatible local presets.

Changes to different files merge automatically. If both devices edit the same
content incompatibly, sync aborts the merge and exits with an error. Your local
version remains committed, the fetched version remains in `origin/main`, and
the remote stays unchanged. Sync prints the conflicting paths and the Git
commands needed to resolve them. After resolving and committing the merge,
run `skctl sync` again. Sync never force-pushes.

Global sync remembers what this device last backed up or restored. Switching
from `sync` to `sync -g` preserves downloaded skills that have not been installed
yet. If local skills and an already downloaded backup both changed, sync stops
and lists the copies to reconcile before retrying.

Dry runs and status fetch Git metadata without changing presets, making
commits, or pushing. A preview lists pending local changes and incoming and
outgoing committed changes; it does not guarantee that a merge will be conflict-free.

Configuration, caches, and the absolute project paths in `applied.json` stay
local. If an older backup includes files outside presets, such as `config.yaml`
from `backup push --config`, sync stops before merging. Remove those files from
the backup or use `backup pull` for an explicit restore.

Symlinked projects receive synced changes to existing skill contents. Copied
skills need `skctl apply --resync`; changes to preset membership still require
selecting or removing the affected project skills.

Sync and backup writes use a shared lock to prevent overlapping operations,
including background automatic pushes. Automatic backup still pushes only;
two-way sync runs explicitly with `skctl sync`.

## Shell completion

Generate completion code for fish:

```fish
skctl completion fish > ~/.config/fish/completions/skctl.fish
```

Bash writes to `~/.local/share/bash-completion/completions/skctl`. Zsh uses a `_skctl` file on `$fpath`.
Preset names complete after `--preset` or `-P`, including `skctl add --preset <Tab>`.

For PowerShell, add the generated script to your profile:

```powershell
skctl completion powershell >> $PROFILE
```

Completions read preset names from `~/.skill-ctl/presets`, so new presets appear without regenerating the script.

## Upstream scope prompt

`npx skills add` may ask for project or global scope after `skctl` already passed `-p`. By default, a Node loader patches that check while the upstream module loads.

If the upstream source changes and the patch no longer matches, `npx skills` runs unchanged and shows its scope prompt. Disable the patch with:

```yaml
npx:
  patch_scope_prompt: false
```

## Skill safety

> [!WARNING]
> Skills run with the agent's permissions. Read `SKILL.md` and inspect included scripts before installation. Check the package source before using `-y` or `--all`. Use `--copy` if you do not want a symlink to follow later source changes.

`skctl` manages skill locations and preset membership. It does not inspect skills for malicious or unsafe instructions, so review every skill yourself before you use it.

## Development

```bash
# Install dependencies
make install

# Run full test suite in parallel
make test

# Run linter
make lint

# Automatically format code
make format

# Run linter and tests together
make check
```

