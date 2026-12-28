# agterm-linux - Linux-maintained agterm fork

[![Build Status](https://github.com/melonamin/agterm-linux/workflows/build/badge.svg)](https://github.com/melonamin/agterm-linux/actions)

**[agterm.com](https://agterm.com)** · [Documentation](https://agterm.com/docs) · [Command reference](https://agterm.com/commands) · [Cookbook](cookbook/)

`agterm-linux` is a Linux-maintained fork of [agterm](https://github.com/umputun/agterm).
It exists to maintain the GTK/libadwaita Linux frontend while tracking upstream agterm as closely
as possible.

Fork goals:

- Maintain 1:1 feature parity with upstream macOS agterm where the Linux platform allows it.
- Keep shared controller/core behavior upstream-compatible and host-free.
- Keep Linux-specific code isolated to the Linux UI, Linux packaging, and platform adapters.
- Avoid product, protocol, or UX divergence unless required by Linux platform constraints.

For macOS builds, releases, and support, use [upstream agterm](https://github.com/umputun/agterm).

## Linux port

The Linux port is a native Swift GTK4/libadwaita frontend over the same shared `agtermCore`
controller, control API, session model, keymap model, and `agtermctl` CLI used by upstream agterm.
The intent is not to create a separate product; it is to keep the Linux UI current with upstream
features while preserving a small, reviewable downstream delta.

Branch model:

- `master` tracks upstream `umputun/agterm:master`.
- `linux-port` is the maintained downstream branch. It combines upstream `master` with the Linux UI,
  Linux packaging, CI, release workflow, and any carried portable core fixes.
- Linux releases are cut from `linux-port`.

Code layout:

- `agtermCore/` is shared Swift code and should remain host-free.
- `agterm-linux/` is the GTK4/libadwaita application.
- `linux/` carries Linux-specific patches and support files.
- `packaging/linux/` carries Linux desktop/Flatpak packaging.
- `scripts/*-linux.sh` are Linux build, run, install, and packaging helpers.

### Linux feature parity and platform differences

The `linux-port` branch carries the upstream v0.50.0 terminal model and control protocol, including
split/scratch/overlay terminals, Quick terminal input and read-back, terminal zoom, fullscreen,
recently closed sessions with grouped undo, light/dark themes, configurable toolbar and sidebar text,
recent-session and attention popovers, agent status in the multi-session dashboard, stable pane status
routing, control-event subscriptions, held command sessions, per-pane restore overrides, persisted workspace
collapse state, workspace focus sets, native script-driven pickers, window minimization, keymap read-back,
session context, split orientation and pane swapping, three restore modes, zmx session inspection and remote
attach, and Ctrl/Shift multi-session selection with batch move, close, flag, status, and drag/drop actions.
It also includes native session and window asks, hooks and event subscriptions, pane-aware HUDs with
Markdown, per-pane backgrounds, cross-window attention, and managed zmx pane leadership.
Use Ctrl+Shift+[ and Ctrl+Shift+] or `agtermctl session go --to back` and `--to forward` to revisit sessions.
Scripted selections leave Back and Forward history intact.
Use `agtermctl keymap check FILE` to check shortcuts against Linux defaults and reserved keys offline.
The recent-session dashboard respects the current sidebar filter.
Drag selected rows together to nest or promote them.
For scripted closes, `session close --expect-companions` checks the expected companion set before closing.
The sidebar shows OSC 9;4 progress and `agtermctl session progress set 35`.
Read progress and navigation availability with `agtermctl tree --json`.
Change workspace name weight in Preferences or with `agtermctl sidebar workspace-weight bold`.

Use the sidebar context menu or `agtermctl session snooze --for 4h` to park a running session and mute its alerts.
Choose the default wake mode under Preferences ▸ Interface, then use Go to Snoozed or `session unsnooze` to bring a session back.
A remote session's snooze applies to the viewing window. The origin keeps its own alert settings.
Use `session select --no-reveal` to leave the sidebar folded and `pick` item `search` strings for hidden search terms.

`agtermctl sidebar panel open --html FILE` docks a trusted file above the sidebar footer.
Add `--all-windows` to open it in every current window. Panel commands default to the selection in their own window.
`agtermctl session overlay page` reads the local WebKitGTK document. Use `--text` for rendered text or `--json` for the address and title.
After an SSH agent refusal, use Retry Connection, `session reconnect` or `window remote reconnect` to resume.

Preferences ▸ Phones manages SSH pairing, inactivity and optional sharing of the terminal theme and cursor.
Select a local terminal before choosing Add Phone.
To browse desktop windows and follow session activity on a phone, enable Live sessions and restart agterm.
The host follows the desktop session’s lock, idle and active state through logind.
When the desktop supplies no activity data, agterm assumes someone is present and defers phone alerts.
Foreground command snapshots refresh every five minutes in restore modes that capture commands.
A crash can lose changes since the last snapshot.

HTML files and URLs can occupy full, floating, or split-pane overlays through `agtermctl`.
Linux renders them with WebKitGTK 6.0, including source identity, navigation, theme variables,
load status in `tree`, and a file-manager action corresponding to macOS Show in Finder.
File pages support the shared DOM command bridge and optional `agterm.request` JavaScript helper,
submitted values, chromeless panels, and page zoom.
URL pages can share cookies and site data with `--persistent`; `browser clear` clears that store
once every persistent page is closed.
Remote panes retain their last screen while retrying a lost SSH connection, with retry reasons in `tree`.
Live panes support `session restart` while preserving their pane identity.
Repeatable keymap leaders, new-session placement preferences, `keymap run`, and `zmx screen` are available.
HTML pages block file transfers by default.
A local HTML file opened with `--js --accept-files` can receive dropped or pasted paths in an `agterm:files` event.
Clipboard images become PNG files, and transfers to remote pages use paths on the origin.
Attached sessions mirror origin status, context, notifications, HUDs, asks, overlays, and split-layout
changes through a presentation stream.
Remote file pages stream their granted assets and bridge requests from the origin through SSH.
Companions appear as nested, collapsible rows, including terminal duplicates and temporary page companions.
Sessions can also live above the named workspaces, without a workspace header.
Use **New Top-Level Session** in the palette, or `agtermctl session new --workspace root`.
**Move to…** chooses a workspace or Top-Level Sessions; **Move Under…** nests a row under another session.
Dragging onto a session nests it; dragging a companion between top-level rows promotes it.
Attached top-level rows follow newly created or moved origin companions without changing the selected session.
Closing an attached page view leaves its origin page alive; a parent shell can respawn while its companions remain.
Remote group attach includes companions with per-member results and can adopt a standalone attached companion
under its matching parent.
Open local images, Markdown and PDFs through terminal links or with `--image`, `--markdown` and `--pdf`.
WebKitGTK renders PDFs from checked bytes without the HTML control bridge.
Markdown also works as a standalone row or companion.
On Linux, Ctrl-click supports local paths under `/home`, including plain printed paths and OSC 8 `file://` links.
An `open` rule in `keymap.conf` can replace the built-in page for a detected file path.
For example, `open *.txt xdg-open "$AGT_PATH"` runs in your home directory with the clicked pane's `AGT_*` context.
For a printed `path:line` reference, the opener also receives the line number in `$AGT_LINE`.
OSC 8 links keep their built-in route, and remote openers receive a bounded private snapshot of the origin file.
Ctrl+Shift+V, the Paste palette action, `session paste`, and terminal drops share file-transfer handling.
Files and folders go to the pane's origin before their paths are pasted; clipboard images stage as PNG files.
Staged pastes expire after 24 hours, and opener snapshots after one hour.
External `agterm://session/<UUID>` links select an existing session through the desktop URI handler.
The macOS automount-root restrictions apply only on macOS; remote file hosts and UNC paths remain blocked on both platforms.
Markdown uses the bundled renderer with contained local pictures; authored scripts, network resources, and
the control bridge are unavailable in generated image and Markdown pages.
The per-pane message bus supports send, read, acknowledgement, and waiting, with pending counts in `tree`.
Runtime session info supports one-line Markdown, timed expiry, and Always, Flagged, or Off sidebar display.
Preferences also controls workspace and session icon visibility, workspace chevrons, and compact sidebar density.
Source/text pages, path:line links, bounded log following, page search, diff highlighting and change navigation,
and inert HTML documents follow upstream v0.43.0.
Generated content pages also work on a session's remote viewer, including text search, wrapping, JSONL expansion,
log following, and diff file navigation through the origin.
Remote windows mirror a headless `agterm-server` or a Live-mode desktop origin through catalog snapshots,
updates, and operation receipts.
The palette offers New Remote Session, Open Remote Window, Detached Sessions and editing `remotes.conf`.
Ctrl+Alt+Shift+R opens the remote attention picker.
Use `agtermctl remote list --json` to identify the local host and `session new --remote HOST --no-select`
to create a remote session without switching to it.
Renaming an attached session updates its origin.
Structural edits run on the origin; closing an ordinary attached row detaches it, while Terminate on Origin ends it there.
Attached terminals and top-level page rows reconnect after relaunch.
Companions can be converted and moved under another parent through GTK and the control API.
Session-bound asks and pickers follow the presenting pane and retain their deadlines.
Markdown links navigate within the granted folder, and remote loopback HTTP links use SSH port forwarding.
`agtermctl server install` installs the exact matching upstream server archive after checking its bundled SHA-256 pin.
See [Linux file pages](agterm-linux/docs/file-pages.md) for controls, limits, and the renderer boundary.
Session and workspace tints, plain or grouped flagged lists, membership editors, and flagged ordering are
available through GTK actions and the control socket.
Overlay hide/show preserves the running program or page, and floating program and page overlays accept
point dimensions with laid-out size read-back.
HUDs support sticky placement, optional frames, and Ctrl-clicked Markdown links.
Asks support text, multiline, radio, checkbox, and Other forms in native GTK surfaces.
The Attach Remote action reads `remotes.conf` and observes edits while the palette is open.
`session restart` can replay a readable foreground program, refusing unsupported observations before ending it.
The Linux control socket and GTK UI share these session actions, including `session lead` on a covered
pane and daemon-backed reads and typing while a local pane follows an attached viewer.
The GTK frontend keeps the content toolbar focused on terminal controls.
Preferences opens with Ctrl+, while Integrations, Keyboard Shortcuts, and About remain available from the command palette.
The Linux command palette offers **Clear Recent Items** whenever recently closed sessions or workspaces exist.
The same app-wide cleanup is available as `agtermctl recent clear`.
Preferences exposes Quick Terminal sizing, cursor shape and blink, and Fresh shells, Re-run commands, or
experimental Live sessions restore.
If agterm cannot read `settings.json` or recognize its restore mode, it protects detached Live processes and blocks preference writes.
Repair the file or explicitly select a restore mode to resume saving settings.
An explicit recovery saves a backup next to the original as `settings.json.bak`, adding a unique suffix if needed.
Live mode uses the bundled pinned zmx runtime for primary, split, and scratch panes.
Scratch processes survive hiding and application relaunch; overlay and Quick terminals remain temporary.
It requires zsh or fish as the password-database login shell or as the absolute shell path in Ghostty’s `command` setting,
with the matching bundled Ghostty integration.
The mode is latched at process startup, and a missing daemon after reboot falls back to recreating the pane
from its last cleanly captured command.
The libghostty pin remains Ghostty v1.4.0 with the compatible upstream v0.43.0 patches.
Kitty clipboard (OSC 5522) text reads and multi-representation writes are supported.
Kitty image reads are not: reads serve text only.
Kitty writes to PRIMARY are unsupported; copy-on-select to PRIMARY still works.
Hidden panes retain their GPU resources.

Linux uses desktop conventions: key labels are Ctrl/Shift rather than Command/Option, native chrome is
provided by libadwaita, and local `file://` links open their containing folder in the default file manager.
Its desktop, notification, and Flatpak application ID is `io.github.melonamin.agterm`, owned by this Linux fork.
Launchers that implement freedesktop Desktop Entry Actions expose **New Session**, **New Window**,
**Quick Terminal**, **Dashboard**, **Recent Sessions**, and **Sessions Needing Attention** when the app icon
is right-clicked.
The first four drive the frontmost GTK window directly; the static Recent and Attention entries open live
in-app palettes because the desktop-entry format cannot publish dynamic session submenus.
Launchers that do not implement the optional actions continue to expose the ordinary app launch unchanged.
Quick Terminal remains an in-window surface with an app-local shortcut on Linux.
The shared `global-hotkey` keymap verb is parsed for configuration compatibility but is only registered
system-wide by the macOS host; Linux does not install compositor-specific global shortcut integration.
Ctrl+Shift+M toggles the most-recently-used dashboard because Ctrl+Shift+D remains the split shortcut.
The content header exposes the same dashboard toggle as a grid button, grouped beside Quick Terminal.
Dashboard and terminal-zoom views use stripped native headers: `Dashboard` or the active session title is
shown with a custom window name when one exists, beside the matching exit button.
These buttons and titles are presentation for the existing `dashboard` and `surface zoom` control paths and
their tree read-back; they do not require another control command.
Closed persisted windows appear as **Open Window: _name_** entries in the command palette and reopen with
their saved workspaces and sessions.
Dropping directories from the file manager onto a workspace or session row opens one session per directory,
and **Reveal in Files** opens a session's focused working directory in the default file manager.
Preferences has a status-driven Integrations page for the CLI, Claude Code hooks, Codex hooks, and the bundled
agent skill.
It shows the exact file plan before a write and never replaces unrelated hooks, skills, or executables.
Linux follows the desktop Reduce Motion preference and the older GTK animation switch:
agent-status glyphs remain visible but stop pulsing while reduced motion is requested.
Before GTK initializes, agterm sets `GDK_DISABLE=gles-api,vulkan` on itself (`GDK_DEBUG=gl-disable-gles,vulkan-disable`
on GTK 4.14–4.15), printing one line whenever it makes the assignment: the bundled Ghostty renderer is desktop-OpenGL-only, and GTK 4.16+
otherwise prefers OpenGL ES for its own paint context, which leaves every terminal on a "needs OpenGL" overlay.
An ordinary value you set yourself is appended to per token rather than replaced; for GDK's inverse `all`
syntax, agterm removes the required flags from the exclusions instead. Spawned shells and anything agterm
launches get your pre-launch values back, and there is no opt-out — on GTK 4.14 and newer both safeguards
are always active in agterm's own process (below 4.14 neither spelling exists, so nothing is set).
GTK4 restores and clamps window sizes to a connected display.
It does not expose reliable programmatic window positioning: Wayland compositors own placement, and the
GTK4 frontend intentionally leaves x/y geometry absent on both Wayland and X11 rather than reporting
coordinates it cannot restore.
The macOS Finder, traffic-light, TCC, entitlement, notarization, Homebrew-cask, and AppKit-specific
instructions later in this inherited document apply only to upstream agterm.
macOS input-source locking and Ignore Reduce Transparency have no GTK equivalent;
Linux leaves input-source selection and transparency policy to the desktop.

Upstream `agterm` is a native macOS terminal for working with AI coding agents across many sessions at once; this fork carries that model to Linux. It is intentionally opinionated: rather than scattering shells across tabs, it organizes them into named workspaces, each holding the sessions for one project or context, so several agent-driven sessions can run side by side and you can move between them without losing track of which is which. The motivation is specific: running several coding agents at once means many long-lived sessions, each progressing on its own, and a tabbed terminal loses track of them quickly. agterm keeps them organized and makes it obvious which session needs you. None of this is limited to agents. It also works as a capable general-purpose terminal for everyday multi-project work.

The design is deliberately minimal: it covers the use cases above and stops there. Features come in two kinds. One is just enough to get the work done. The other is the small set of things other terminals get wrong, done the way they should have been. There is no deep agent integration and no attempt to invent a new way of working with agents. You get a sensible minimum out of the box, plus a complete control API and CLI on top. Almost everything is scriptable, so anything past the defaults you build yourself instead of waiting for it to ship.

What it does:

- **Workspaces.** Sessions are grouped under named workspaces like "work" and "personal", which keeps a screen of concurrent sessions organized. You reach a session by name, by recency, or from the keyboard.
- **Control API and CLI.** A bundled tool, `agtermctl`, drives almost everything over a local socket: create sessions, type into them, run a program in an overlay and read its exit status, move and resize windows, or post a notification tied to a specific session. A script or an agent can set up and drive its own layout, and send you a notification from the session it was working in.
- **Reviews.** An agent asks you to read a plan, a diff or an HTML page. You write notes on its lines, answer the questions it pinned there, and it gets everything back when you press Submit.
- **Splits, scratch, and overlays.** Split a session into two shells side by side or top and bottom, open a scratch terminal over it, or run a program in a full or floating overlay without disturbing the shell underneath.
- **Companions.** Keep a log tail, a watcher, a second shell, or an HTML page pinned under a session in the sidebar: companions move, fold, and close with it. Duplicate as Companion copies a session's split layout and starts another copy of each pane's program.
- **Remote sessions.** Attach a session from another host through key-based SSH, including its split and companions, with `agtermctl zmx attach --companions`. Status, notifications, HUD, and context follow the origin session.
- **Three restore modes.** Restore fresh shells, rerun cleanly captured commands, or keep primary and split processes alive with zmx. Linux packages include the pinned zmx runtime.
- **Agent skill.** An installable skill teaches Claude Code or Codex the control model and the `agtermctl` commands, so an agent running inside agterm can build its own layout, run overlays, manage windows, and show images inline without you explaining the API. On Linux, manage it from **Preferences ▸ Integrations**.
- **Agent status.** A coding agent reports its state (active, blocked, or completed) onto its session's row, so you can see which of many running agents needs you. On Linux, inspect and install the Claude Code, Codex, Pi, OpenCode, GitHub Copilot CLI, Antigravity CLI, and shell hooks from **Preferences ▸ Integrations**.

A lot of "does it have X?" questions have the same answer: bind X yourself. A `command` line in `keymap.conf` turns any shell line into a key chord, and an overlay gives an interactive program a real terminal over the session, so a file manager, a git UI, or a database browser is one line away. Bigger workflows become scripts, which is what the [cookbook](cookbook/) collects.

See the [Linux cookbook notes](agterm-linux/docs/cookbook.md) for host paths and native Docker networking.

You are not meant to write those lines by hand. Install the agent skill (Help ▸ Install Agent Skill…) and ask the agent in your session for what you want, and it writes the line with the right syntax, targeting, and PATH handling. [Extend agterm](https://agterm.com/docs#extend) shows that, and teaches enough of the model to read and change what comes back.

For the real terminal work, rendering, VT parsing, and shell I/O, `agterm` embeds [Ghostty](https://ghostty.org)'s engine (libghostty); everything above is `agterm`'s own.

![agterm](docs/screenshots/main.png)

<details>
<summary>More screenshots</summary>

The dashboard: several sessions' live output in one view-only grid, watched at once. A single click drops into any of them:

![Dashboard](docs/screenshots/dashboard.png)

An agent's interactive prompt mid-session, with attention glyphs on the sessions that need you:

![Agent prompt](docs/screenshots/agent-prompt.png)

The attention list, collecting every session that needs you, sorted blocked then active then completed:

![Attention list](docs/screenshots/attention.png)

A split session (agent and shell side by side) with the action palette open:

![Action palette](docs/screenshots/action-palette.png)

A full-screen diff TUI running inside a session:

![Diff TUI](docs/screenshots/diff-tui.png)

The yazi file manager in a floating overlay over the active session, from one `command` line in `keymap.conf`:

![Floating overlay](docs/screenshots/floating-overlay.png)

The fuzzy session palette for jumping to any session by name:

![Session palette](docs/screenshots/session-palette.png)

A session's right-click context menu:

![Context menu](docs/screenshots/context-menu.png)

The keymap editor:

![Keymap editor](docs/screenshots/keymap-editor.png)

A split session, two panes side by side on different color themes:

![Split session](docs/screenshots/split-theme.png)

A file open in the quick terminal, the window's shared scratch overlay:

![Quick terminal](docs/screenshots/quick-terminal.png)

</details>

## Install

### Linux

Linux releases are published from this fork as DEB, RPM, Arch, and relocatable tar artifacts.
Download them from the [agterm-linux releases page](https://github.com/melonamin/agterm-linux/releases).
These formats use the host's WebKitGTK 6.0 package, including its web and network process helpers.

Install the native package for Ubuntu 24.04 / Debian 13 or newer compatible systems:

```sh
sudo apt install ./agterm-linux-vX.Y.Z-x86_64.deb
```

On a modern Fedora-compatible system with glibc 2.39 or newer:

```sh
sudo dnf install ./agterm-linux-vX.Y.Z-x86_64.rpm
```

On Arch Linux, install the release package directly; no AUR account or helper is required:

```sh
sudo pacman -U ./agterm-linux-bin-X.Y.Z-1-x86_64.pkg.tar.zst
```

Arch packages are included for stable releases and `+linux.N` revisions, starting with the next release.
Prereleases retain DEB, RPM, and tar formats.
Download a new package and repeat `pacman -U` to upgrade; GitHub Releases is not a pacman repository.

The tarball bundles the Swift runtime, libghostty, Ghostty resources, and zmx but expects GTK4,
libadwaita, WebKitGTK 6.0, and libcurl from the host.
Agent status hooks also require Python 3 and jq:

```sh
tar xzf agterm-linux-vX.Y.Z-x86_64.tar.gz
./agterm-linux/bin/agterm-linux
```

All release binaries are built for x86_64 on Ubuntu 24.04.
Each release includes consolidated SHA-256 checksums and GitHub build-provenance attestations,
including the Arch package when present.

```sh
sha256sum --ignore-missing --check agterm-linux-vX.Y.Z-SHA256SUMS
gh attestation verify agterm-linux-bin-X.Y.Z-1-x86_64.pkg.tar.zst --repo melonamin/agterm-linux
```

Arch users can build the binary package by running `makepkg -si` inside `packaging/aur/`.
The `agterm-linux-bin` AUR package is maintained separately; automated updates require an SSH key
authorized by its existing maintainer, configured as this repository's `AUR_SSH_PRIVATE_KEY` secret.
Stable Linux releases and `+linux.N` revisions update AUR after GitHub publication.
Prereleases are excluded, older release rebuilds cannot downgrade AUR, and an unconfigured key skips
publication with a notice while preserving the GitHub release.
The publisher uses the maintained workflow's package template, so older tags need not contain AUR files.
CI builds and installs the current packaged release in clean Arch and exercises its GTK and WebKit paths.

### macOS

This fork does not publish macOS builds. Use [upstream agterm](https://github.com/umputun/agterm)
for macOS releases and Homebrew installation.

Pre-built upstream releases are for **Apple Silicon (arm64) Macs running macOS 14 or later**.

### Optional integrations

None of these integrations is needed to use agterm as a terminal.
On Linux, press **Ctrl+,** and open **Preferences ▸ Integrations**, or choose **Manage Integrations…** from the command palette.
Each row shows its status and target, and every install, update, or repair presents the exact file plan before applying it.

- **Command Line Tool** reports a DEB/RPM-owned `/usr/bin/agtermctl` as package-managed and never replaces it.
  A relocatable tar or development build can create an agterm-owned launcher at `~/.local/bin/agtermctl`.
  Flatpak application paths are sandbox-local, so the app does not create a host launcher into one; install a native package or use the tar archive for a persistent CLI.
- **Agent Status Hooks** safely installs Claude Code, Codex, Pi, OpenCode, GitHub Copilot CLI, Antigravity CLI, and shell lifecycle hooks, preserves existing settings and file modes, and reports malformed or user-owned conflicts for manual resolution.
  The Preferences action and `agtermctl integration install hooks` intentionally operate offline on host configuration.
  They do not use the control socket or add a `Command` case because requiring a running agterm instance would be less reliable and would put filesystem ownership in the wrong boundary.
  Pi must have created `~/.pi/agent` first; restart Pi or run `/reload` after installation so it loads the managed extension.
- **Agent Skill** installs or updates the bundled skill for detected Claude Code and Codex directories, while refusing to overwrite an unrelated skill named `agterm`.

The macOS upstream app exposes the equivalent one-time actions in its **Help** menu.

## Build from source

<details>
<summary>Build steps</summary>

### Linux

Requirements:

- Swift 6.3.2.
- GTK4, libadwaita, WebKitGTK 6.0, libepoxy, pkg-config, git, curl, ca-certificates, and xz.
- Python 3 and jq at runtime for agent status hooks; DEB, RPM and Arch installs include these dependencies.
- SVG image loading at runtime for toolbar and sidebar icons (`librsvg2-common` on Ubuntu/Debian).
- WebP image loading at runtime for image and Markdown pages (`webp-pixbuf-loader`).
- zsh, required by the shared `agtermCore` tests.
- Zig 0.17.0 for Ghostty and zmx (install with mise; set `GHOSTTY_ZIG` when not using mise).

```sh
scripts/setup-linux.sh
cd agterm-linux && swift build
```

`scripts/setup-linux.sh` builds the pinned libghostty and zmx revisions and stages Ghostty's exact theme
dependency, shell integration, and compiled `xterm-ghostty` terminfo.
It reuses vendored caches only when libghostty matches the current architecture, the Ghostty resources are
complete, and the zmx revision matches; release staging rejects a partial cache.
The libghostty cache stamp includes every applied patch.
Both runtimes use explicit Linux targets with baseline CPUs; the zmx cache stamp includes its target and patches.
Linux applies upstream's mailbox teardown patch at `83fb956` (Ghostty v1.4.0), before its renderer patches.
At runtime Linux advertises `TERM=xterm-ghostty` only when both shell integration and the sibling terminfo database
resolve, and safely uses `TERM=xterm-256color` when they do not.

This builds the GTK app and the Linux-local `agtermctl` executable from `agterm-linux/`.
The Linux CLI intentionally lives in the Linux package so Glibc/socket portability code does not leak into
upstream macOS-owned `agtermCore`.

Install `patchelf` before staging a relocatable tarball.
The staging script points both release binaries at the bundled libraries.

```sh
scripts/setup-linux.sh
cd agterm-linux && swift build -c release
cd ..
scripts/dist-linux.sh
```

The release set uses one staged payload for tar, DEB, RPM, and Arch.
It additionally requires nFPM, ImageMagick, RPM tools, `cpio`, and Docker for the Arch build
(plus `zstd` to extract the resulting Arch package for local verification):

```sh
scripts/package-linux.sh 0.33.1
scripts/verify-linux-packages.sh 0.33.1
# Stable releases/revisions: Docker builds and tests the same local payload in clean Arch,
# exports the package to dist-linux, and updates its consolidated checksum manifest.
scripts/test-aur-package.sh 0.33.1 dist-linux
scripts/verify-linux-packages.sh 0.33.1
```

The Arch build reuses `packaging/aur/PKGBUILD` with local, checksum-verified sources;
it does not require the release to exist on GitHub or AUR credentials.
It installs the package and exercises the installed GTK/WebKit/resources before exporting it.
The release workflow attests and publishes the complete artifact set only after this check passes.
Use `scripts/verify-published-linux-release.sh TAG --require-arch` to verify a new stable release;
omit the option when checking historical releases that predate Arch artifacts.

The GitHub release workflow pins and verifies nFPM before packaging.
Branch and release CI compile the GTK package in Swift 6 language mode and run the complete real GTK
accessibility smoke suite in an isolated HOME, state directory, control socket, D-Bus session, and X display.

Local helper scripts:

- `scripts/run-linux.sh` builds and runs the GTK app from the checkout.
- `scripts/install-linux.sh` installs a personal build into `~/.local`.
- `scripts/flatpak-linux.sh` builds and installs the local Flatpak manifest.
- `scripts/test-linux-ui.sh` runs the GTK accessibility smoke suite locally under Xvfb (the same
  scenarios CI runs; works on dbus-broker hosts — the script pre-starts the AT-SPI registry).
  It also checks rendered forms and floating overlays; see [Linux visual validation](agterm-linux/docs/visual-validation.md).
  The input-method regression requires IBus and its GTK4 module (`ibus ibus-gtk4` on Ubuntu/Debian).

### macOS

macOS source builds are kept for upstream parity, but this fork does not publish macOS artifacts.

Requirements:

- macOS 14 or later.
- Xcode 26 with `xcodegen` on `PATH`, plus its Metal Toolchain (auto-downloaded on first setup).
- Homebrew, for the `zig@0.15` formula `scripts/setup.sh` builds libghostty with.
- Node.js 22.7+ (or 20.19+ on the 20.x line) on `PATH` for the OpenCode status-plugin unit tests (`OpenCodeStatusHookTests` spawns it; those versions unflag module-syntax detection for the plugin's bare `.js`). The app itself does not need Node at runtime; without a qualifying Node those tests skip.

```sh
scripts/setup.sh   # build libghostty from ghostty source + stage resources (idempotent; first run takes a few min)
scripts/run.sh     # setup, generate the Xcode project, build Debug, launch
```

A `Makefile` wraps these as a convenience front door: `make run` (build Debug + launch), `make build` (Debug, no launch), `make release` (Release build), `make deploy` (Release build + copy to `~/Applications`), `make test`, and `make dist VERSION=x.y.z` (release DMG — signed + notarized when a Developer ID cert is present, otherwise ad-hoc). Run `make` with no target to list them.

`scripts/build.sh` produces a Release build without launching. The unit tests run independently of Xcode and libghostty:

```sh
cd agtermCore && swift test
```

`scripts/test.sh` is a wrapper for the same command. UI behavior (rename, close, move, drag, add-session) is covered by XCUITests in `agtermUITests/` that drive the running app through the accessibility API:

```sh
xcodebuild test -project agterm.xcodeproj -scheme agterm -destination 'platform=macOS'
```

</details>

## Fork maintenance

The maintained Linux branch is updated by first syncing `master` from upstream, then merging it into
`linux-port`:

```sh
git fetch upstream
git switch master
git merge --ff-only upstream/master
git push origin master

git switch linux-port
git merge master
```

Shared `agtermCore` changes should stay portable, upstream-compatible, and acceptable to the macOS upstream.
Linux-only behavior, including Glibc/socket portability and Linux CLI glue, belongs under `agterm-linux/`,
`linux/`, `packaging/linux/`, or Linux-specific scripts.

Linux releases use tags in the `linux-vX.Y.Z` namespace and are built from `linux-port` only.
If Linux-only fixes must follow an already-published upstream-matched release, use an immutable
`linux-vX.Y.Z+linux.N` revision tag instead of moving or replacing the published tag.
The release workflow checks out the exact existing tag, reruns shared-core tests and strict SwiftLint,
builds and validates the release formats, then publishes the x86_64 artifacts, consolidated SHA-256
checksums, and GitHub build-provenance attestations.
Rebuilding an existing tag uses the maintained workflow and the exact tagged source without moving the tag.
Release notes copy the matching upstream product notes, omit its macOS installation boilerplate, and
append a separate Linux section with formats, compatibility, verification, and source details.

Create and push the tag after the release commit is already on `linux-port`:

```sh
git switch linux-port
git pull --ff-only origin linux-port
git tag -a linux-v0.33.1 -m "agterm-linux v0.33.1"
git push origin linux-v0.33.1
```

An existing tag can be rebuilt from the Actions UI or with:

```sh
gh workflow run release-linux.yml --ref linux-port -f tag=linux-v0.33.1
```

Verify a downloaded release with either mechanism:

```sh
sha256sum --check agterm-linux-v0.33.1-SHA256SUMS
gh attestation verify agterm-linux-v0.33.1-x86_64.tar.gz \
  --repo melonamin/agterm-linux
```

The Flatpak manifest remains a local, experimental packaging path.
It is not a release channel until host-shell execution is deliberately designed for the sandbox.

## Concepts

agterm arranges terminals into a small hierarchy. These are the only terms you need; the sidebar, menus, and shortcuts all map onto them.

**Session.** A session is one running shell with a name, a working directory, and its own scrollback. It is the unit you work in and the row you see in the sidebar. A new session takes its name from the basename of its directory; rename it to pin a custom name, clear the name to go back to the basename. New sessions open in your home directory by default, or in the current session's directory, or in a fixed folder (set in Settings). A session runs until you close it or its shell exits, and it comes back on the next launch with its directory, font size, and split state restored.

**Panes.** A session can split into two shells side by side. Both panes are part of the same session and share one sidebar row; a split is one session with two terminals, not two sessions. One pane is focused at a time, and the divider position is remembered.

**Scratch terminal.** Every session has an extra shell, the scratch terminal, that you toggle on over the session and hide again without killing it. It opens in the session's directory and is for a quick aside next to your main work. It belongs to that one session; Live sessions mode restores its running process across launches.

**Quick terminal.** The quick terminal is a single throwaway shell per window, not tied to any session. It drops over whatever session is active, for a command unrelated to what you are working on, and hiding it keeps the shell alive. It is not restored across launches.

**Overlay.** An overlay runs one program in a temporary terminal over a session and disappears when the program exits, leaving the session as it was. It is mostly driven from the control API to launch an interactive program (a diff viewer, a process monitor) over a session without replacing its shell. See [Scripting agterm](#scripting-agterm).

**Terminal zoom.** Zoom fills the whole window with one terminal surface — a pane, the scratch, an overlay, or the quick terminal — hiding the sidebar and collapsing the title bar to a slim strip that keeps the window title and an exit button. Cmd+Shift+Return toggles it on the active surface (rebindable as `toggle_terminal_zoom`; the exit button, ⌘W, and View ▸ Toggle Terminal Zoom all leave it). It is a view mode, not a layout change: entering closes transient chrome (an open palette or search), and exiting restores split ratios, focus, and visibility exactly as they were. Everything else keeps running behind the zoomed surface, and a script can zoom any surface by id with `agtermctl surface zoom`. Distinct from macOS window zoom and full screen, which size the window itself.

**Dashboard.** For watching several agents or builds at once, the dashboard shows sessions' live output side by side
in a grid (laid out `ceil(sqrt(n))`), overlaid on the window.
The cell unit is a session+pane: a non-split session is one cell, and a split session shows as two cells — its
left/primary and right/split panes.
Each cell's name chip also reflects the session's agent status, filling with the status color and pulsing while it
blinks, so a session that needs attention stands out in the grid.
On macOS, Reduce Motion suppresses the repeating animation while preserving the status color and text.
It is view-only — no cell's terminal takes input; the keyboard navigates a highlight between cells with the arrow
keys, Enter (or a single mouse click on a cell) jumps into that session and focuses that exact pane (and closes the
grid), and Esc closes it.
It is opened over the control channel with `agtermctl dashboard <ids…>` — or with `agtermctl dashboard --mru` to
fill the grid from the window's most-recently-used sessions instead of naming ids — and closed with `--close` (or
Enter/Esc).
An id can carry a `:left` or `:right` suffix to include only that pane, matching the
`dashboardMembers` read-back; bare ids still include every pane. Invalid suffixes reject the command,
while a valid `:right` for a session without a split is reported as unresolved. If a watched right pane
is promoted after the primary shell exits, the dashboard keeps watching it as the new left pane.
The most-recently-used grid also has a built-in opener: **⌘⇧D** on macOS or **Ctrl+Shift+M** on Linux (or
**Navigate ▸ Dashboard**, the command palette's **Dashboard**, or the title-bar grid button) toggles it, auto-sized,
so the recent-sessions view is one keystroke away without a script.
Cell fonts can be sized absolutely with `--font-size` or scaled to the grid with `--auto-size`; the nine-cell cap
counts panes, so a set whose panes exceed nine is capped with the drop reported, and `--window` picks a window
(default frontmost).
The dashboard and terminal zoom are mutually exclusive.

**Workspace.** A workspace is a named group of sessions for one project or context, for example "work" or "personal". Sessions belong to a workspace and can move between workspaces while still running, keeping their shell and scrollback. There is always at least one workspace.

**Window.** A window is a whole set of workspaces and sessions in its own on-screen macOS window, with its own sidebar. Each window has its own sessions, so "work" and "personal" can run as two separate windows at once, each with its own tree. You keep a library of windows and open one per on-screen window; the windows open at quit reopen on the next launch with their frames. Windows are also fully scriptable: `agtermctl window` can create, raise, move, resize, and minimize them, so a few lines of shell can give every window the same frame and park all but the one you are on, turning several windows into what feels like one that switches contents. Right-click agterm's Dock icon for New Session, New Window, Quick Terminal, Dashboard, recent sessions, and sessions needing attention. The Dock menu is scoped to the last-active window: its lists and actions stay tied to that window even if another window comes forward while the menu is open. New Window is the exception — a new window belongs to no existing one, so it stays available whatever the last-active window is doing.

**Flagging and focus.** Two ways to cut down a busy sidebar. Flag a few sessions from different workspaces to get a flat working-set view of just those; a flag is durable and survives a move. Focus a set of workspaces to hide the rest, with a one-click way back. **Focus** in a workspace row's context menu zooms to that one workspace, and **Add to Focus** marks it alongside whatever is already marked — marking alone never narrows the tree, so a working set is built row by row with everything still on screen and applied once with the grid button at the bottom of the sidebar. A marked workspace row draws a heavier grid icon; the button applies or suspends the filter without losing the set, and is disabled when nothing is marked. Creating a workspace while the filter is on adds it to the set, and selecting a session outside the set suspends the filter rather than discarding it. The set is per-window and remembered across restarts. The two are independent.

Sidebar session rows support Shift-click range selection and Cmd-click toggling on macOS or Ctrl-click toggling on Linux for batch work.
Right-clicking inside a multi-selection keeps the batch for Flag/Unflag, Close, and Move to; right-clicking outside narrows to the clicked row.
Dragging from a selected row moves the selected sessions as one ordered block.
**Copy Name** — under Rename on a session or workspace row — puts that one row's name on the clipboard.
**Duplicate Session** — in a single session's context menu, under Copy Name — opens a fresh session in the same workspace, right after that one, in its current directory (a plain new shell: only the directory carries over, nothing else about the session does).

**File-manager integration.** In the tree view, drag folders from Finder on macOS or the desktop file manager on Linux onto a workspace or session row to open one session per folder there; drop on empty sidebar space to use the focused/current workspace.
Drop on empty sidebar space to use the current workspace, or the focused one when the filter is applied to exactly one workspace (the only case where the tree shows a single unambiguous target).
Collapsed workspaces spring open while you hover and close again if you cancel.
Dropping more than 20 folders at once is rejected.
**Reveal in Finder** on macOS or **Reveal in Files** on Linux opens the focused pane's current directory (and is disabled if that directory no longer exists).
Folder-picking panels also start in the focused pane's directory when it is available.

**Notifications.** A program in any session can raise a desktop notification (via OSC 9 / 777, or the control API). It shows as a banner and a count badge on the session's row unless that exact terminal surface is already focused in the active window; an explicit `agtermctl notify` request always delivers. Clicking the banner jumps to the exact pane that raised it and reopens its encoded window if it was closed in the meantime. Upstream macOS can optionally bounce its Dock icon while the app is in the background; Linux omits that setting because desktop shells provide no portable equivalent. The badge clears on selection or physical input according to the Badge Reset preference, or headlessly with `agtermctl session seen` — so an orchestrator driving a session over the socket can acknowledge its notifications without pulling focus to it (`agtermctl tree --json` reports each session's `unseen` count). For a coding agent that just needs to say it is waiting on you, [Agent status](#agent-status) is usually the better fit.

**Agent status.** A coding agent in a session can report its state (active, blocked, completed) onto that session's row, so a screen of concurrent agents shows which one needs you. See [Agent status](#agent-status) for wiring it up.

## Keyboard and navigation

agterm is built to run from the keyboard. Every action has a shortcut and appears in the menus, and three fuzzy palettes cover the rest (type to filter, Enter to run, Esc to dismiss):

- the **session switcher** (Ctrl-P) jumps to any open session by name or working directory;
- the **action palette** (Ctrl-Shift-P) runs any command by name (new, rename, close, split, toggle scratch, move a session, change font size, and so on);
- the **custom-commands palette** (Ctrl-Shift-O) lists the shell commands you define in `keymap.conf`.

On Linux there is no separate custom-commands palette: Ctrl-Shift-O is **Open Directory…** there, `custom_command_palette` ships unbound, and the shell commands you define in `keymap.conf` appear in the Ctrl-Shift-P action palette tagged `custom`, each showing any chord you bound to it in the shortcut column.

For jumping back to sessions you have been working in, a Ctrl-Tab switcher walks a most-recently-used list across every workspace, macOS app-switcher style: hold Ctrl and tap Tab to move through it, release to switch, and a single tap flips straight back to the session you were just in. The list survives a relaunch, so the switcher works right after your sessions restore. A title-bar clock button opens the same list for the mouse: a popover of the sessions you have used recently, tinted to the terminal theme, that you hover to highlight and click to switch to. Shortcuts also step between adjacent sessions, panes, and windows.

On Linux, app shortcuts remain usable after switching from a Latin layout to a non-Latin layout such as Russian, Greek, Hebrew, Arabic, or Thai.
An ASCII-capable layout such as US, Dvorak, Colemak, French, or German remains semantic, so its own letters and shifted punctuation are not rewritten to US keys.
A layout that cannot type the complete ASCII alphabet resolves every shortcut key by its physical ANSI position, matching upstream macOS behavior and avoiding punctuation exceptions in Greek and Hebrew.
Terminal copy/paste/select-all also work on any layout: Ctrl+Shift+C, Ctrl+Shift+V, and Ctrl+Shift+A ship as bundled physical-key (`key_c`/`key_v`/`key_a`) defaults that match by keycode rather than the produced glyph, mirroring the upstream macOS defaults that use `super+key_*` for the same reason. C, V, and A are three separate binds, so rebinding any of them takes its own `keybind` line in `<config dir>/ghostty.conf` (an `unbind` line frees the physical default first — see docs/troubleshooting.md).
Ctrl+Shift+Tab reverses an active Ctrl-Tab cycle, and the reserved Ctrl+Tab variants are consumed by the session switcher rather than sent to the terminal.

The same recently-used history decides where you land when you close the session you are in: agterm returns you to the session you were most recently working in, not to whichever row happens to sit next to the one that closed. The pick stays inside the closing session's workspace, inside the flagged set in flagged view, and inside marked workspaces while the workspace filter is applied. It widens beyond the workspace only when nothing remains there, and beyond the visible set only when that too is exhausted. If no recent session qualifies, it falls back to an adjacent visible row, or to the first session of another workspace when the closed session was the last in its own.

## Accessibility

On macOS, voice-dictation tools can treat the on-screen terminal pane as an editable text area and insert
text at the cursor. Inserts containing newlines, tabs, or other controls use bracketed paste so compatible
programs receive them literally. The terminal grid is not mirrored as readable accessibility text, and a
dictation tool that repeatedly sends its full revised transcript may concatenate drafts. On Linux, GTK
exposes the app chrome to AT-SPI, but libghostty renders the terminal in a `GtkGLArea`, which is not an
AT-SPI `EditableText` surface. Accessibility clients therefore cannot insert text directly into the Linux
terminal grid. Use `agtermctl session type --stdin` for keyboard semantics, or the normal clipboard/paste
path. Implementing editable terminal insertion would require a custom GTK accessible-text widget/provider;
GTK does not supply that bridge for `GtkGLArea`. Sidebar rows are not keyboard-focus targets on Linux; the
selected row is exposed to AT-SPI as selected, and session navigation is driven by keybindings, the
palettes, or `agtermctl session go`.

## Settings

On Linux, press **Ctrl+,** or choose **Preferences…** from the command palette.
The interface font-size setting scales and clamps command palettes, control pickers, recent-session rows,
and the session switcher to the available terminal area. GTK transient windows are centered by the
Wayland/X11 window manager, so the Linux frontend cannot apply the macOS-only horizontal offset that
centers a separate palette window over the terminal pane rather than over its parent window.
Both routes remain available when the toolbar is hidden.
The GTK Preferences dialog has **General**, **Appearance**, **Interface**, **Notifications**, **Agent Status**, **Key Mapping**, and **Integrations** pages.
Common options use native controls and apply live: mouse behavior, new-session directories, command restoration, close behavior, font and light/dark themes, terminal opacity, toolbar mode, sidebar tint and text size, inactive-pane muting, notifications, status colors and desktop bell, and auto-follow behavior.
The Key Mapping page shows the active path and parse diagnostics and can open or reload `keymap.conf`.

Advanced terminal configuration remains in `<config directory>/ghostty.conf`, and key bindings remain in `keymap.conf`.
`settings.json` is internal persistence, not a supported text configuration surface.
The global Ghostty config is opt-in and loads before the agterm-scoped file.
On Linux, Wayland/X11 compositor settings own background blur, so Preferences explains that boundary and intentionally has no blur toggle.
On macOS, upstream Settings uses **Cmd+,**, retains the platform-owned blur control, and offers Dock-icon bounce for background notifications.
It also adapts transparency and status animation to the macOS Reduce Transparency and Reduce Motion accessibility settings.

The toolbar has three modes: **Normal**, **Compact** (the default), and **Hidden**.
Hiding it does not disable **Ctrl+,**, keyboard shortcuts, or command-palette access.
The Interface page independently shows or hides title-bar actions and sidebar footer actions, including the
hover-revealed add-session button on each workspace row.
These choices affect presentation only; the corresponding keyboard, palette, and control actions remain available.

Upstream macOS can attach an optional sound to a delivered notification so Focus and Do Not Disturb govern
the interruption together with the banner.
Linux's portable `GNotification` API has no sound field, so the GTK frontend intentionally omits that picker
instead of playing audio independently of the desktop's notification policy.

The theme picker (View ▸ Select Theme…, or the action palette) previews each bundled theme on the open terminals as you move through the list, so you see it before committing. Enter commits and syncs it to Settings; Esc reverts to the one you started on. While following the system appearance, the picker edits the theme for the appearance you are in; the control channel drives both slots with `agtermctl theme set --light NAME --dark NAME` (or either flag alone).
On Linux, the GTK window chrome reads its palette from the same finalized Ghostty configuration as the terminal, so colors loaded through an agterm-scoped `config-file` import also theme the header and sidebar.

## Scripting agterm

`agterm` can be driven from a script over a local unix-domain socket through a companion CLI, `agtermctl`. This is for personal scripting: commands manage workspaces and sessions, inject text, invoke control actions, and subscribe to control events. Terminal output is not streamed; use `session text` when a script needs to read a terminal buffer.

To open a terminal at a directory without the CLI, run `agterm-linux <path>` on Linux or `open -a agterm <path>` on macOS.
agterm adds a session in that directory to the last-active window.
The socket equivalent, and the way to place the session precisely, is `agtermctl session new --cwd <path>`.

The sections below cover the common cases. Every command, with its arguments, return value, and errors, is documented in the **[Command reference](https://agterm.com/commands)**.

The macOS app bundles `agtermctl` inside `agterm.app`; upstream's **Help ▸ Install Command Line Tool…** action puts it on `PATH`.
Linux package and portable-build behavior is described under [Optional integrations](#optional-integrations).

To let a coding agent drive agterm without you explaining the API, install the bundled agent skill from **Preferences ▸ Integrations** on Linux or the upstream **Help** menu on macOS.
Claude Code and Codex share the same skill format, so it installs to detected `~/.claude/skills/agterm/` and `~/.codex/skills/agterm/` destinations.

The same skill is also published as a plugin from this repository, which is the better route if you keep your agent's config somewhere other than `~/.claude` or `~/.codex` — the agent does the installing, so the skill lands wherever that agent actually looks, and updates through the agent's own plugin commands:

### Claude Code

```sh
claude plugin marketplace add umputun/agterm
claude plugin install agterm@agterm
```

### Codex

```sh
codex plugin marketplace add umputun/agterm
codex plugin add agterm@agterm
```

Use one route or the other, not both — a machine with both ends up with two copies of the skill, and which one the agent picks is not defined. Adding the marketplace clones this whole repository, which is an app rather than a skill library; both CLIs take a `--sparse` option on `marketplace add` to limit the checkout, and it needs to cover the marketplace manifest as well as `plugins/agterm`.

On macOS, upstream `agtermctl` lives in the `agtermCore` Swift package.
On Linux, this fork builds the CLI from the Linux package to keep Linux socket code out of upstream-owned core:

```sh
cd agterm-linux && swift build -c release --product agtermctl-linux
# the binary is at agterm-linux/.build/release/agtermctl-linux
```

For example, with `agtermctl` on `PATH`:

```sh
ws=$(agtermctl workspace new demo)                        # capture the new workspace's id
sid=$(agtermctl session new --workspace "$ws" --cwd "$PWD" --no-select)
agtermctl session split on --axis horizontal --target "$sid" # add a top-and-bottom shell
agtermctl session type $'pwd\n' --target "$sid"           # drive a session you are not looking at
agtermctl session text --target "$sid" --lines 10         # read its terminal back
agtermctl msg send "build done" --to "$sid:bottom"        # leave a message in the bottom shell's mailbox
agtermctl session status blocked --target "$sid"          # set the sidebar status glyph
printf '%s\n' staging production | agtermctl pick --prompt "Deploy where?"   # open the native picker
agtermctl ask "Deploy now?" --button yes=Deploy --button no=Not\ yet --default no  # ask a question, get the button
agtermctl tree --json                                     # dump the whole model as JSON
```

`session type` returns once the keystrokes are queued, so a following `session text` races the shell, and `pick` and `ask` block until someone answers.

Linux also has local integration commands that do not connect to the control socket and work while agterm is stopped:

```sh
agtermctl integration status
agtermctl integration status --json
agtermctl integration install hooks --dry-run
agtermctl integration install hooks [--json]
agtermctl integration install skill --dry-run
agtermctl integration install skill [--json]
```

`status --json` returns `{"items":[...]}` in stable CLI, Claude hooks, Codex hooks, Agent Skill order.
Each item has `kind`, `state`, `path`, optional `version`, and `detail`; states are `not-installed`, `installed`, `update-available`, `partial`, `conflict`, or `unavailable`.
An install `--dry-run --json` returns `kind`, `steps`, `warnings`, `conflicts`, and `canApply` without changing files.
When a multi-target install contains a protected conflict, agterm can still apply independently safe targets, reports the skipped conflict, and exits with status `2`.
Exit status `2` means a protected conflict, `4` means a filesystem operation failed after the preview, and `1` covers unavailable bundled resources.
ArgumentParser reports malformed command lines with exit status `64`.
These local commands ignore `--socket` and do not require a running app.

Each command targets a session or workspace by its UUID, a unique prefix of that UUID (git-style), or the keyword `active` (the selected session / current workspace). `--target` defaults to `active`, so the current one rarely needs to be named. Mutating commands normally print the affected id; batch `session close` and `session move` accept repeated `--target` options and print the number of sessions actually changed. `tree` prints the workspace and session tree. Add `--json` for the raw response, or `--socket PATH` to override the socket path. The exit code is zero on success, non-zero on error.

On macOS, sessions come back on the next launch with their directory, font size, and split state. **Settings ▸ General ▸ Restore sessions** chooses fresh shells, re-run commands, or live sessions. Live mode wraps every primary and split pane; scratch, overlay, and quick terminals remain temporary. A clean quit leaves each live process running and captures the foreground command as a fallback. The next launch reattaches when the daemon survived. If the daemon is missing after an orderly machine restart, zmx creates it with the captured command; the pane remains live and later launches reattach normally.

The fallback has three exclusions. A pane in a window closed before quit has no capture and starts a fresh shell if its daemon is missing. A hard power loss or force quit never reaches capture. A command refused by `restore-denylist.conf`, carrying a control character, or captured with invalid UTF-8 also starts a fresh shell. SIGTERM leaves live daemons running but skips the clean-quit capture path. `agtermctl zmx list` shows every daemon and the pane that claims it, `agtermctl zmx prune` clears the detached ones no pane claims, and `agtermctl restore mode` reads or sets the policy without opening Settings. Switching away from Live sessions and restarting ends the detached live processes. A launch that still requests Live sessions but cannot use it preserves them for a later eligible launch.

Live restore keeps the running process, usable text and TUI state, and normal terminal colors. The reconstructed screen does not retain inline images, earlier OSC 133 prompt markers, program-changed palette entries, or hyperlink metadata already attached to cells. New output after reattach behaves normally.

### Native picker

`agtermctl pick` reads choices from stdin and opens agterm's native fuzzy picker.
Input can be nonblank lines or a JSON array of objects with `id`, `label`, and an optional `subtitle`.
The default call blocks and prints terminal-result JSON: picked item, custom query, or cancellation.
Use `--allow-custom` to accept a query that does not match an item, `--window` to target another open window, and `--follow` to raise that window.

```sh
printf '%s\n' staging production | agtermctl pick --prompt "Deploy where?"

pick_id=$(printf '%s\n' alpha beta | agtermctl pick --no-block | jq -r '.id')
agtermctl pick result "$pick_id"      # bare JSON result; exit 1 while pending, 2 when cancelled
agtermctl pick cancel "$pick_id"
agtermctl tree --json | jq -r '.result.tree.pickPending // empty'
```

Only one picker can be pending per window.
The top-level `pickPending` tree field carries its id and is omitted after it resolves.

### Control events

`agtermctl events` continuously prints app control events. It subscribes from the current tail, so events that happened before the command started are not replayed. Human output is concise; `--json` writes one bare JSON event per line and flushes it promptly for pipelines:

```sh
agtermctl events
agtermctl events --json --kind status --kind notify
agtermctl events --json --kind session.created,session.closed --limit 250
```

The event kinds are `status`, `notify`, `session.created`, `session.closed`, and `tree.changed`. Every event has an app-wide `seq`, a Unix `ts`, its `kind`, applicable `window`/`workspace`/`session` ids, and a kind-specific `payload`. Status payloads carry the session name, normalized status including explicit `idle` clears, a `blink` boolean, and optional pane, color and shape fields. Notification payloads carry the effective title and body. Session lifecycle payloads carry the session name. `tree.changed` is a 100 ms coalesced signal that a window's workspace/session names, membership, or ordering changed; read `tree --json` for the new snapshot.

The app retains the latest 4,096 events for its current process run. A raw `events.read` request with no cursor returns an empty batch whose `run` and `next` fields anchor a subscribe-from-now cursor. Resume with the pair using `agtermctl events --run RUN --after NEXT`; both options are required together. `--kind` may be repeated or comma-separated, `--limit` defaults to 100 and accepts 1 through 1,000, and filtered reads still advance the global cursor past nonmatching events. The streaming CLI polls immediately while draining events and waits 250 ms only after an empty page.

The `--json` stream contains bare event objects, not the batch envelope, so a client that needs restart-safe resume must save `run` and `next` from raw `events.read` responses. A changed app run, expired cursor, or cursor ahead of the current sequence is a hard error with the current anchor in the raw response. `agtermctl events` exits non-zero for these cursor errors, server errors, or a missing app/socket; it never silently starts over. Stop a healthy stream with the usual SIGINT or SIGTERM behavior.

`--workspace`/`--target` take an id, a unique id prefix, or `active` — never a name. (`session new` also accepts `--workspace-name <name>` to target a workspace by its sidebar label, plus `--create-workspace` to make it when none matches — the two are mutually exclusive with `--workspace`.) To create a workspace and then open a session in it, capture the printed id:

```sh
agtermctl tree                                   # print the workspace/session tree with ids
ws=$(agtermctl workspace new work)               # create a workspace, capture its id
agtermctl session new --workspace "$ws" --cwd ~/src/agterm  # open a session in it, print its id
agtermctl session new --command "ssh user@host"  # run a command as the session's process (like kitty launch; no typed command, closes on exit)
agtermctl session new --command "sh -c 'clear; ssh user@host'"  # --command is argv-style (no shell); wrap in sh -c for ;, $VAR, redirects
agtermctl session new --command "zsh -lc 'make test'" --wait  # hold the session open after the command exits (press any key to close) so its final output stays readable; --wait needs --command
agtermctl session new --name "myhost" --command "ssh user@host"  # pre-name the session (sidebar label set at creation)
agtermctl session new --workspace-name servers --create-workspace --name "myhost"  # open in the "servers" workspace, creating it if absent (idempotent)
agtermctl session new --after active             # create right after the current session (--before to precede it); the anchor's workspace is used
agtermctl session new --cwd ~/src/agterm --no-select  # create in the background without switching to it (the current session stays active)
agtermctl session duplicate --target 9f3c        # a second plain shell in that session's workspace and cwd, right after it (only the directory carries over)
agtermctl session type --target 9f3c $'make test\n'      # inject text into a session by id prefix
echo 'make test' | agtermctl session type --target active --stdin
agtermctl session go --to next                   # step to the next session (next|prev|first|last; wraps at the ends, within the visible set)
agtermctl session move --to up                   # reorder the active session within its workspace (up|down|top|bottom)
agtermctl session move "$ws"                      # relocate the active session to another workspace (appends)
agtermctl session move --after 9f3c              # place the active session right after another (--before to precede it); relocates cross-workspace if the anchor lives elsewhere
agtermctl session move "$ws" --target 9f3c --target abcd  # move a batch as one ordered block; --after/--before also accept repeated --target
agtermctl session close --target 9f3c --target abcd       # close a batch with one grace-period undo
agtermctl workspace move --to top                # reorder a workspace among its siblings (up|down|top|bottom)
agtermctl workspace new work --collapsed          # create a workspace closed in the sidebar (fill it with session new --no-select without it opening)
agtermctl workspace collapse --target "$ws"       # collapse one workspace in the sidebar tree; workspace expand re-opens it (per-workspace, unlike sidebar expand/collapse)
agtermctl session split toggle                   # split the active session
agtermctl session resize --split-ratio 0.7       # set the primary-role fraction; directional grow options follow physical sides
agtermctl session scratch toggle                 # show/hide the active session's scratch terminal (on|off|toggle)
agtermctl session flag on                        # flag the active session for the flagged working-set view (on|off|toggle|clear)
agtermctl session reveal --target 9f3c           # reveal the focused pane's cwd in Finder
agtermctl session seen --target 9f3c             # clear a session's unseen-notification badge without visiting it (focus-free)
agtermctl sidebar mode flagged                   # show only the flagged sessions as a flat list (tree|flagged|toggle)
agtermctl workspace focus on                     # mark the active workspace alone and apply the sidebar focus filter (on|off|toggle|add)
agtermctl workspace focus add --target a1b2      # mark another workspace too; add never narrows the tree on its own
agtermctl workspace filter on                    # apply the marked set (on|off|toggle); filter off suspends it without losing the set
agtermctl session search "error"                 # open the search bar and highlight matches; prints the "N of M" counter
agtermctl session search --next                  # step to the next match (--prev steps back, --close hides the bar)
agtermctl quick toggle                           # toggle the quick terminal (show|hide|toggle)
agtermctl quick type 'ls -la'$'\n'               # type into the frontmost window's quick terminal (or --stdin); quick text reads it back
agtermctl surface zoom                           # fill the window with the active terminal surface (show|hide|toggle)
agtermctl surface zoom show --target "surface:$AGTERM_SESSION_ID:right"  # zoom a specific surface by id (ids in tree --json)
agtermctl dashboard "$a" "$b" "$c" --auto-size   # view-only grid; a split session is two cells, capped at 9 panes (--font-size N | --auto-size; --close)
agtermctl dashboard --mru --auto-size            # ...or fill it from the window's most-recently-used sessions (no ids)
agtermctl font inc                               # increase the session's (main pane's) font size
agtermctl font dec --pane right                   # shrink just the split pane's font (--pane left|right|scratch)
agtermctl theme set --light "Builtin Light" --dark Dracula  # set the light/dark theme slots (--dark none turns following off)
```

`session type` types the text as real keystrokes, and every newline is a real Return press — so a trailing newline submits the command, and a multi-line payload runs line by line (a multi-line shell construct like a `for` loop is entered across the shell's continuation prompts and runs as one command). Note the `$'…\n'` quoting: a literal `\n` inside plain single quotes reaches the CLI as two characters, not a newline; use `$'…\n'` or pipe a real newline via `--stdin`. Typing goes to the session's left (main) pane by default; `--pane right` types into the split pane instead (an error when the session has no split), and `--pane scratch` reaches the session's scratch terminal even while it is hidden. `session text` takes the same `--pane`, so an agent can read a hidden scratch's output (e.g. a deploy you ran there) without leaving it open. `font inc|dec|reset` also takes `--pane left|right|scratch`, so you can resize just the split pane's font (an error when there is no split); only the main pane's size is remembered across a restart.

`session copy` returns the target session's selected text in the response (it does not touch the system clipboard), so a script can move a selection from one session to another:

```sh
sel=$(agtermctl session copy --target 9f3c)      # the selected text in session 9f3c
agtermctl session type --target work --select "$sel"  # paste it into another session
```

With no selection it exits non-zero with `no selection`. The selection must be made in the terminal (drag/Shift-click); `session copy` only reads it.

`session paste` pastes the system clipboard into a session (the socket analogue of ⌘V), and `session select-all` selects the session's entire buffer (the analogue of ⌘A) — pair `select-all` with `copy` to grab the whole buffer:

```sh
printf 'deploy staging' | pbcopy
agtermctl session paste --target work            # lands at the prompt, not submitted
agtermctl session select-all --target 9f3c       # then read it all back
agtermctl session copy --target 9f3c
```

These are also the Edit menu's Copy/Paste/Select All (⌘C/⌘V/⌘A), which act on the focused terminal (or a focused text field).

`session overlay open` runs a program in an ephemeral terminal on top of a session (full size, hiding the single/split content underneath). It is meant for launching an interactive program over a session — the overlay grabs focus, and when the program exits the overlay vanishes and the session reappears unchanged:

```sh
agtermctl session overlay open "revdiff HEAD~3" --target 9f3c  # review the last 3 commits over session 9f3c
agtermctl session overlay open "htop"                          # on the active session
agtermctl session overlay open "htop" --size-percent 70        # a floating, framed panel at 70% of the pane
agtermctl session overlay open "revdiff HEAD~3" --size-percent 80 --background-color "#2a1a3a"  # tint the overlay pane
agtermctl session overlay open "revdiff HEAD~3" --target 9f3c --follow  # switch the user to session 9f3c as the overlay opens
agtermctl session overlay open "make test" --wait              # keep the overlay open after exit (press a key to close)
agtermctl session overlay open "make test" --block             # block until it exits; exit with its status
agtermctl session overlay resize --size-percent 60 --target 9f3c  # resize an open overlay to a floating 60% panel
agtermctl session overlay resize --full --target 9f3c          # switch it back to the full-pane overlay
agtermctl session overlay close --target 9f3c                  # close it from a script
```

By default an overlay opens on its `--target` without switching the active session — full and floating both run their program in the background and appear when the user visits that session; pass `--follow` to select the target as the overlay opens (a no-op if it is already active). `session overlay resize` changes an already-open overlay in place — `--size-percent N` (1–100) makes it a floating panel, `--full` switches it back to full size — and the program keeps running across the change. By default it closes the instant the program exits; `--wait` keeps it on a "press any key to close" prompt so you can read the program's final output. A `*` `(overlay)` tag in `agtermctl tree` marks a session whose overlay is open.

`--block` runs the program in the overlay (rendering normally) and blocks until it exits, then exits with the program's status — useful in a script that needs the outcome of an interactive run. The program's output stays its own concern: a TUI writes its result to its own file (for example `revdiff --output=…`) which the script reads, while `--block` reports only the exit status (the overlay never captures stdout). `--block` can't be combined with `--wait`; `session overlay result` reports the last overlay's exit status on demand for a manual open → poll flow.

By default the overlay fills the pane, drawn translucent, hiding the session beneath it. Pass `--size-percent N` (1–100) for a *floating* variant instead: an opaque, framed panel sized to N% of the pane in both dimensions and centered in it, with the session still visible around it. Useful for a small auxiliary program (a picker, a monitor) that you want floating over — not replacing — the terminal you're working in. It composes with `--block` (a blocking floating overlay). Like a full overlay it opens in the background and runs even when the target is not active; pass `--follow` to switch the user to the target as it opens.

An overlay can also show a local HTML file or a web page instead of running a program:

```sh
agtermctl session overlay open --html ./report.html --cwd . --navigation --follow
agtermctl session overlay open --url http://localhost:5173/ --navigation --js
agtermctl session overlay reload --current
agtermctl session overlay close
```

`--cwd` grants an HTML file access to assets within that directory; omit it for a self-contained
page with no local file access.
Page JavaScript is off by default and requires `--js`.
The `--navigation` toolbar adds browser navigation and Open in Browser, plus Show in Files for local
pages or Copy Link for URLs.
The page's load state and current address are readable in `tree --json` under `htmlOverlays`.
`session overlay result --page ID` reads a submitted or dismissed HTML page outcome.
File pages can use `data-agterm` buttons and forms with page JavaScript disabled; `--js` also enables
`agterm.request("session.rename", {args: {name: "Review"}})`.
Use `session overlay submit VALUE` to return a value and close the page, or open with `--block`
to wait for that outcome.
`--chromeless` hides the toolbar on file pages, and Ctrl+/Ctrl−/Ctrl+0 adjust page zoom.
URL pages use ephemeral storage by default; `--persistent` shares a store within the active state directory.
`agtermctl browser clear` waits for storage removal and refuses while any persistent page remains open.
The overlay `text` and `copy` commands apply only to program overlays.
The [HTML document overlay recipe](cookbook/html-doc-overlay/) contains generated-page examples.

A session's terminal surface is created lazily — it does not exist until the session has been shown at least once, or until agterm reattaches a Live session that kept running through a restart. Injecting text into a never-shown session therefore fails with `session not realized` unless you pass `--select`, which selects the session (realizing its surface) before injecting:

```sh
id=$(agtermctl session new --cwd ~/src/agterm)
agtermctl session type --target "$id" --select $'echo hello\n'
```

`agtermctl window` drives the named windows. `window list` prints `id  name  [open]  [active]` (raw with `--json`); the other subcommands take a window id, a unique prefix, or `active` (the frontmost):

```sh
agtermctl window list                            # id  name  [open]  [active]
w=$(agtermctl window new work)                   # create and open a window, capture its id
agtermctl window new proj-b --minimized          # create one already parked in the Dock
agtermctl window select "$w"                     # raise it (opening it first if it was closed)
agtermctl window rename "$w" personal            # rename it
agtermctl window minimize "$w" on                # park it in the Dock (off restores, toggle flips)
agtermctl window close "$w"                      # close its on-screen window (the bundle is kept)
agtermctl window delete "$w"                     # delete it (the last window can't be deleted)
```

A global `--window <id>` option on the session, workspace, `tree`, and `font` commands targets a *specific* window's tree instead of the frontmost one (the window must be open). Without it, those commands act on the frontmost window:

```sh
agtermctl tree --window "$w"                              # the tree of window $w
agtermctl session new --window "$w" --cwd ~/src/agterm       # open a session in window $w
```

Inside a session's shell, `agterm` injects environment variables a script can read: `AGTERM_ENABLED=1`, `AGTERM_WINDOW_ID`, `AGTERM_WORKSPACE_ID`, `AGTERM_SESSION_ID`, `AGTERM_SOCKET` (the live control-socket path), `AGTERM_PANE` (which pane this shell runs in — `left` for the main pane, `right` for the split, or `scratch`; unset in an overlay), and `AGTERM_PANE_ID` (a stable per-surface token the agent-status hook forwards as `session status --pane-id`, so a status from a pane whose role went stale — a split survivor promoted into the main pane, then re-split — still resolves to the pane's current slot; `session restore --pane-id` takes the same token, except that there an unresolvable one is an error rather than a silent main-pane fallback, since it would otherwise pin the wrong pane's command). So a script running in a session can drive its own window without hard-coding ids:

```sh
agtermctl session new --window "$AGTERM_WINDOW_ID" --cwd .   # open a sibling session in this window
agtermctl session type --target "$AGTERM_SESSION_ID" $'\n'   # type into this very session
agtermctl tree --socket "$AGTERM_SOCKET"                     # reach the same agterm this shell runs in
```

## Cookbook

The [cookbook](cookbook/) collects complete `agtermctl` workflows, each in its own directory with a README and, where it needs one, its scripts: switching the sidebar to a single project, closing a project's workspaces and bringing them back later, picking a path with `fzf` and typing it into the shell, and giving each tab its own Claude Code or Codex conversation across a restart. They are written to be copied into your own setup and edited, not only read; [cookbook/CONTRIBUTING.md](cookbook/CONTRIBUTING.md) has the rules for adding one.

Recipes come from other people as well as the maintainer. Every one is reviewed before it is accepted, but they are shell scripts you run on your own machine against your own sessions, and several close sessions or delete workspaces, so read a recipe before you run it.

## Customizing keys

`agterm` reads a user-editable, kitty-flavored keymap file at `~/.config/agterm/keymap.conf`. It does two things: rebind the built-in menu shortcuts, and define custom shell commands bound to keys (and listed in the action palette). The file is optional — the app ships with working defaults, and a commented starter `keymap.conf` is written on first launch. The directory holding it can be changed in **Settings ▸ Key Mapping** (the field shows the active path, with a "Choose…" picker and "Use Default").

The format is line-based with two verbs. Blank lines and lines starting with `#` are ignored:

```
# rebind a built-in to a single chord (mods joined by +; no leader sequences for built-ins)
map cmd+shift+l   toggle_split
map ctrl+shift+k  command_palette

# define custom commands ("name" shows in the palette; chord is optional)
command "Open in Zed"  cmd+shift+e  open -a Zed {AGT_SESSION_PWD}
command "Lazygit"      ctrl+a>g     agtermctl session overlay open lazygit --socket {AGT_SOCKET}
command "Deploy"                    ./deploy.sh
```

A chord is modifier words joined by `+` and a base key, e.g. `cmd+shift+e` or `ctrl+\``. The modifiers are `ctrl`, `cmd`, `opt`, and `shift`. The base key is a single character or one of `tab`, `space`, `return`, `delete`, `left`, `right`, `up`, `down`. A key you type with Shift is written as `shift+<base key>` (the base key, not the shifted symbol): `shift+/` for `?`, `shift+5` for `%`, `shift+=` for `+`, `shift+.` for `>`. A custom command's chord may also be a leader sequence — chords separated by `>`, e.g. `ctrl+a>g` (press `ctrl+a`, then `g`). A `command` with no chord is palette-only. A custom command's chord must include a modifier: a bare key like `a` is rejected with a diagnostic and the line is treated as palette-only, so a binding can't silently shadow a plain terminal key. The same diagnostic appears when the shell line simply starts with a bare key name — a single character, or one of the named keys like `up` or `tab` — and the line is kept as palette-only with its shell command intact.

Chords are written in Latin and keep working on a non-Latin keyboard layout. A layout that cannot type ASCII — Russian, Greek, Hebrew, Arabic, Thai — resolves every chord by the physical key position, so `cmd+o` still fires on the key marked O even though it types `щ`. A layout that can type ASCII binds what it types, so an alternative Latin layout keeps its own letter positions: on Dvorak, `cmd+o` follows the O you actually type.

The bindable built-in action names are:

```
new_window         rename_window      delete_window
new_workspace      rename_workspace   delete_workspace
new_session        open_directory     rename_session     duplicate_session
close_session      reopen_recent      undo_close         clear_status
increase_font_size decrease_font_size reset_font_size
toggle_split       toggle_scratch     toggle_search
toggle_sidebar     toggle_flag        toggle_flagged_view
focus_left_pane    focus_right_pane   focus_workspace    toggle_workspace_filter
previous_session   next_session       first_session      last_session
previous_attention_session            next_attention_session
quick_terminal     session_palette    command_palette
custom_command_palette                show_attention
select_theme       toggle_fullscreen  toggle_terminal_zoom
dashboard
```

On Linux the title-bar button tooltips are rendered from the table of **default** chords, never from the loaded keymap, so a `map` line that rebinds e.g. `toggle_sidebar` does not change what the tooltip says — not after `keymap reload`, and not in a window opened afterwards either. The binding itself works; only the hint is stale. The command palette (`ctrl+shift+p`) always renders the effective chord.

The shell line of a `command` may use these `{AGT_X}` tokens, expanded at fire time (the same values are also exported as `$AGT_X` environment variables on the spawned process):

```
{AGT_SESSION_ID}   {AGT_SESSION_NAME}   {AGT_SESSION_PWD}
{AGT_WORKSPACE_ID} {AGT_WORKSPACE_NAME}
{AGT_WINDOW_ID}    {AGT_WINDOW_NAME}
{AGT_PANE}         {AGT_SELECTION}      {AGT_SOCKET}
```

The context is resolved from the focused pane's session, so a custom command runs in that session's working directory and can read its current selection. A launcher chord still fires when the window has no active session (every session closed, for example after an SSH disconnect): `{AGT_WINDOW_ID}` and `{AGT_SOCKET}` still resolve, so `agtermctl session new --command "ssh …"` stays usable. A command whose body references a session, workspace, or selection token does nothing in that state (whether run from a chord or the action palette), so it can never run with those tokens silently empty. `{AGT_PANE}` is the pane the shortcut fired from — `left` (main), `right` (split), or `scratch` (the session's scratch terminal) — so a script can route a follow-up `agtermctl session type --pane "$AGT_PANE"` back into the very pane it was invoked in. A custom command runs as a detached `/bin/sh -c`. On Linux its standard streams are disconnected through `/dev/null`; a spawn error or non-zero exit shows a transient toast only in the originating window, if that window is still open.

Because it runs detached with no controlling terminal, a custom command suits fire-and-forget launches — GUI apps (`open -a …`), scripts, one-off shell lines — not interactive or full-screen programs: a TUI like `lazygit` run bare has no TTY to draw into and exits immediately. The `Lazygit` example above launches it the right way, in an overlay terminal that *does* have a TTY (`agtermctl session overlay open`, passing `{AGT_SOCKET}` so the CLI reaches this very app; add `--size-percent 80` for a floating panel instead of full-size). A per-session scratch terminal (`agtermctl session scratch on --command lazygit`) works too.

A `{AGT_X}` token is substituted **raw** into the shell line — convenient, but unsafe for content you don't control. `{AGT_SELECTION}` is the obvious case, but a remote host can also set the session title (OSC) and report the working directory (OSC 7), so `{AGT_SESSION_NAME}` and `{AGT_SESSION_PWD}` are equally unsafe to interpolate raw. For any such content prefer the matching `$AGT_X` environment variable, quoted, e.g. `"$AGT_SELECTION"` — the shell quotes it for you so it can't inject syntax.

Open the file in your editor with **File ▸ Edit Keymap…** or the ⌃⇧P palette ("Edit Keymap"): it opens in a 95% overlay running `$VISUAL`/`$EDITOR` (falling back to `vi`), and reloads automatically when you save and quit. The editor is resolved through your interactive login shell, so an `$EDITOR`/`$VISUAL` set anywhere your normal terminal picks it up (including `~/.zshrc`) is honored.

After editing the file, apply it with **File ▸ Reload Keymap**, the action palette (⌃⇧P → "Reload Keymap"), or `agtermctl keymap reload`. A malformed line never discards the rest of the file — it surfaces in the diagnostics list in Settings ▸ Key Mapping (and `keymap.reload` returns the diagnostic count) while the good lines still apply.

To check what is actually bound, `agtermctl keymap list` prints every built-in with the chord it resolved to, the custom commands, each diagnostic in full, and the key equivalents the menu bar is really carrying. If a binding will not fire, compare the last two: an action whose chord no menu item holds is usually a menu problem, not a keymap one. The one deliberate exception is `undo_close` (⌘Z), which is delivered by a key monitor rather than a menu item so it never appears under the menu list.

v1 limitations:

- Built-in rebinds are single-chord only; leader sequences (`ctrl+a>g`) work only for custom commands.
- A `map` line may not bind a bare, modifier-less arrow (`map left previous_session`): a built-in rides an always-on key equivalent, so a bare arrow would swallow the key in the terminal, the palettes, the dashboard grid, and every text field. Any modifier makes it bindable — `map cmd+shift+left previous_session` is fine. Custom commands already require a modifier on every chord.
- The literal `+` and `>` can't be a bare key token (they are the chord-joiner and leader separators), but those keys are still bindable as `shift+=` and `shift+.`. Only `increase_font_size`'s default ⌘+ shows as a glyph rather than editable text, because its stored form doesn't round-trip through the file.
- The Ctrl-Tab MRU session switcher, Ctrl-1/Ctrl-2 pane focus, and Linux Ctrl+, Preferences shortcut are reserved and not rebindable.
- On Linux, the action palette shows live kitty syntax (for example `cmd+shift+e`) for both custom commands and built-in shortcuts. On macOS, built-ins use glyphs (⌘⇧E) while custom commands use kitty syntax.

## Ghostty config

`agterm` builds its terminal config from these sources, each overriding the one before it:

```
ghostty's bundled defaults  →  ~/.config/ghostty/config  →  <config dir>/ghostty.conf  →  agterm Settings
       (lowest)                  (your global config,           (agterm-scoped,             (UI wins)
                                   OFF by default)                always loaded)
```

agterm is self-contained: **by default it does not read your global `~/.config/ghostty/config`**, so a config written for the standalone Ghostty.app never silently changes agterm. Turn on **Settings ▸ General ▸ Use my global Ghostty config** to fold it into the chain.

`<config dir>/ghostty.conf` is the place to customize agterm. It sits next to `keymap.conf` (default `~/.config/agterm/ghostty.conf`; the directory is the one set in **Settings ▸ Key Mapping**), is always loaded, and is scoped to agterm so the standalone Ghostty.app never reads it. Put any ghostty config key there to override the bundled defaults for agterm only. The keys agterm manages from its Settings window (font, theme, background opacity and blur, scroll speed) still win, because the generated Settings file loads last, so set those in Settings and put everything else here. The file is optional: a commented starter is written on first launch and stays a no-op until you edit it.

A common use is making the macOS Option key send Alt:

```
macos-option-as-alt = true
```

Put that in `ghostty.conf`. It also works in your global `~/.config/ghostty/config` once you enable the toggle above. The full key reference is at <https://ghostty.org/docs/config>.

A `keybind` you write here follows ghostty's own rules, which differ from `keymap.conf`: a bare letter or digit binds the *character* the active layout produces, so `keybind = super+opt+ctrl+g=text:hello` stops firing the moment you switch to a non-Latin layout, where that key types `п`. Prefix the key with `key_` to bind the physical position instead:

```
keybind = super+opt+ctrl+key_g=text:hello
```

That form works on any layout. agterm's own bundled defaults already use it for ⌘C, ⌘V, and ⌘A, which is why copy, paste, and select-all keep working on a Cyrillic or Greek layout.

Programs running in the terminal can read and write the macOS clipboard over OSC 52. agterm prompts before a program **reads** your clipboard, because a read hands its contents (which may include passwords or tokens) back to the program; a normal ⌘V paste is never prompted. Clipboard **writes** go through by default, matching other terminals so a remote `tmux`/`vim` yank still reaches your clipboard. To gate writes too, set `clipboard-write = ask` (prompt) or `clipboard-write = deny` (block) in `ghostty.conf`. Each prompt offers *Don't ask again this session*, which remembers your choice until agterm quits.

A ⌘-click on a `file://` link — the kind `ls --hyperlink`, `eza`, and many compilers emit — reveals the file in Finder instead of opening it. A terminal renders untrusted program output, so a link could point at a `.app` or `.command`; revealing selects the file without running it, which is the security boundary — actually opening it stays a separate, explicit action. Web (`http`/`https`) and `mailto` links still open as before. A `file://` link that names another host is ignored rather than revealed, so a stray link can't trigger a Finder network mount.

Open the file with **File ▸ Edit ghostty.conf…** or the ⌃⇧P palette ("Edit ghostty.conf"): it opens in a 95% overlay running `$VISUAL`/`$EDITOR` (falling back to `vi`), the same as Edit Keymap, and reloads when you save and quit. Apply edits made elsewhere with **File ▸ Reload Config**, the action palette ("Reload Config"), or `agtermctl config reload`. A malformed line does not break the load: the bad lines are skipped and the good ones still apply. The diagnostic count (shown in a banner and returned by `config.reload`) covers every ghostty config source, not just `ghostty.conf`, because the diagnostics do not record which file they came from. The Console log shows the offending line.

## Agent status

On Linux, the installer adds the Interrupt hook when Claude Code reports version 2.1.101 or newer.
Claude Code 2.1.335 and later emit this event when a cancellation should clear the active glyph.

A coding agent running in a session can flag its status on that session's sidebar row, so you can tell at a glance which of many concurrent agents needs you. The status shows as a small tinted glyph just left of the notification badge: a filled circle for `active`, `blocked`, and `completed`, tinted muted lavender-grey, amber, and green in that order, and nothing at all for `idle`. The glyph shows on every non-idle session, the selected one included. A one-time `completed` flash auto-clears once you visit the session.

The glyph's shape is configurable per state under **Settings ▸ Agent Status ▸ Colors and Shapes**, where each state has its own color well and shape picker on one row. The six shapes are circle (the default), square, triangle, diamond, capsule, and star, each drawn in that state's current color. Choosing a distinct shape per state adds a second signal alongside the tint, so the states stay apart at a peripheral glance and without depending on hue. The tab's Reset button returns the colors, the shapes, and the blocked sound to their defaults.

When the sidebar is hidden the per-session glyphs go with it, so the same signal remains available through the title-bar bell and attention list. The optional **title-bar bell** (turn on **Show attention indicator** in Preferences ▸ Notifications on Linux or Settings ▸ Notifications on macOS; off by default) reflects the window at a glance: dimmed when nothing needs attention, plain when a session is active or completed, and a filled amber bell when any session is blocked. Clicking it opens a **popover** of just this window's non-idle sessions, each with its status glyph, sorted blocked → active → completed (newest change first); hover to highlight and click a row to jump to that session. A blocked or completed row also reveals the pane that set its status; an active row keeps your existing pane selection. Pressing ⌃⇧I, choosing **Navigate ▸ Go to Attention…**, or the action palette's "Show Attention" opens the same **attention list** as a searchable palette, where Enter jumps to the session. On macOS, right-clicking agterm's Dock icon exposes the last-active window's same ordered list under **Sessions Needing Attention**, alongside its recent sessions. Over the control channel, `agtermctl tree --json` reports each session's `status` (omitted when idle) and `statusPane` (`left`|`right`|`scratch` — which pane set the status, omitted when idle or unset).

**Auto-follow blocked sessions.** When several agents run at once, a session that blocks is easy to miss. Turn on **Settings ▸ Agent Status ▸ Auto-follow blocked sessions** (Disabled by default, or a 5s/10s/30s/60s/5m idle timeout) and, after you have been idle from input for that long, the window selects and focuses the oldest waiting blocked session, so you are pulled to whatever agent is waiting. It is per-window and window-wide (crossing workspaces within the window). Auto-follow pulls you to each blocked session at most once: after you have been shown a block and moved on (even without replying), it will not pull you back to it, so it walks the waiting blocks oldest-first, shows each once, then stays quiet. A session becomes eligible again only after it leaves blocked and re-enters it (a fresh block). Being parked on a blocked session likewise suppresses jumps while you stay on it. The opt-in **Don't auto-follow away from a running session** (off by default) also holds the selection put while the current session is `active`. Over the control channel, `agtermctl tree --json` reports the window's `idleMs` (milliseconds since your last input, live) and `autoFollowMs` (the configured timeout in milliseconds, omitted when Disabled); `agtermctl window list --json` reports `autoFollowMs` per window (as of the last refresh), but not the live `idleMs`.

For a coding agent this overlaps with a desktop notification: both are ways for a session to get your attention, and in agentic use either can carry the same "I need you" signal, so the two are largely interchangeable. The difference is what stays behind. A notification (OSC 9/777 or `agtermctl notify`) is a one-shot banner and badge with no lasting state. Agent status is a typed, persistent state that stays on the row until you act on it, tells working (`active`) apart from waiting (`blocked`) and finished (`completed`), and powers the attention list, the title-bar bell, and attention navigation (⌃⌥↑/↓). So for an agent flagging that it needs you, prefer agent status: it is more accurate and plugs into the attention UI, while a notification is best kept for a one-off nudge that needs no follow-up.

An agent sets it over the control channel:

```sh
agtermctl session status active --target "$AGTERM_SESSION_ID"      # agent started working
agtermctl session status blocked --target "$AGTERM_SESSION_ID"     # waiting on you
agtermctl session status completed --auto-reset --target "$AGTERM_SESSION_ID"  # done; clears when seen
agtermctl session status blocked --sound default --target "$AGTERM_SESSION_ID" # waiting on you, with a beep
agtermctl session status blocked --color '#ff0000' --target "$AGTERM_SESSION_ID" # per-call red tint
agtermctl session status blocked --shape triangle --target "$AGTERM_SESSION_ID" # per-call triangle glyph
agtermctl session status blocked --pane right --target "$AGTERM_SESSION_ID" # a split-pane agent tags its pane
agtermctl session status idle --target "$AGTERM_SESSION_ID"        # clear it
```

`<state>` is one of `idle | active | completed | blocked`. `--blink` requests an attention pulse; macOS Reduce Motion suppresses the repeating sidebar and dashboard animation while keeping the status visible, and the pulse resumes if Reduce Motion is disabled. `--auto-reset` makes the indicator clear back to idle the moment you visit (select) the session — used for a finished result you only need to notice once; without it the status is kept until something changes it. `--sound` plays a one-shot sound when the status is set — `default` for the system alert sound, or a system sound name (`Basso`, `Blow`, `Bottle`, `Frog`, `Funk`, `Glass`, `Hero`, `Morse`, `Ping`, `Pop`, `Purr`, `Sosumi`, `Submarine`, `Tink`, plus any custom sound in `~/Library/Sounds`); it is optional and entirely caller-driven, so the agent decides when a status change is worth an audible nudge. If you'd rather have a blocked prompt always make a sound without touching the hooks, set **Settings ▸ Agent Status ▸ Blocked sound** to a system sound (default None) — it plays whenever a session becomes `blocked`, and an explicit `--sound` on the call still overrides it. `--color` (`#rrggbb`) overrides the glyph tint for that one call — it rides the status, so the next `session status` without `--color` reverts to the configured color; use it to distinguish states beyond the fixed palette (say, a caller-specific blocked color). `--shape` (`circle`, `square`, `triangle`, `diamond`, `capsule`, or `star`) overrides the silhouette the same way, reverting to the configured shape on the next `session status` without it, so a script can mark one session for the length of a run. Both read back on `tree` as the session's `statusColor` and `statusShape`, each reporting the per-call override only.

On Linux, `default` and named status sounds map to the desktop bell, and the blocked-sound picker offers
**None** or **Desktop bell**.
This keeps the cross-platform control request valid without pretending that macOS sound catalogs exist on Linux.

`--pane` (`left`|`right`|`scratch`, defaulting to `left` = the main pane when omitted) records which pane set the status, which has two effects: a status set from a background pane survives foreground typing in a *different* pane (only a keystroke in the owning pane clears it), and when the status needs attention (`blocked` or `completed`), any GUI selection of the session (auto-follow, attention nav ⌃⌥↑/↓, plain session nav, the command palettes, a macOS Dock-menu session, and a sidebar click) reveals and focuses the tagged pane — flipping to the split, or showing a hidden scratch — instead of the main pane. An `active` status is informational and keeps your existing pane selection. An agent that blocks or completes in a split or scratch should therefore set its own pane to be found (the control `session go next-attention` only steps the selection, it does not itself move focus into the pane). It reads back on `tree` as each session's `statusPane`. The target session can live in any window, frontmost or not.

Typing into a session that's flagged for your attention (`blocked` or `completed`) clears its status back to idle, so answering a prompt or re-engaging with a finished session drops the glyph immediately. An `active` (working) session is left alone for ordinary typing — except an interrupt keystroke, Esc or Ctrl-C, which cancels the agent and also clears the glyph, so dismissing a prompt drops it at once even if the `blocked` waiting-state hadn't appeared yet.

To wire this up automatically, use **Preferences ▸ Integrations** on Linux or **Help ▸ Install Agent Status Hooks…** on macOS. It copies the scripts to `~/.config/agterm/agent-status/`, adds a `source` line to `~/.zshrc`, `~/.bashrc`, and `~/.config/fish/config.fish` for the generic shell integration, and merges Claude Code hooks into `~/.claude/settings.json` (backing up the prior file as `.bak`, or leaving it untouched and skipping the merge if it isn't valid JSON): a prompt sets `active`, each tool that runs re-asserts `active` (so the status returns to active when work resumes after you answer a permission prompt), the Stop event sets `completed --auto-reset`, and a permission prompt sets `blocked`. Native and extracted builds bake in their stable bundled `agtermctl` path; AppImage and Flatpak builds retain the runtime `PATH` lookup so they never save a temporary mount or sandbox path. Re-running the installer is idempotent.

For Codex, the installer merges a matching set of lifecycle hooks into `~/.codex/config.toml` (writing a `.bak` first, and only when you already have a `~/.codex` directory). Codex's `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PermissionRequest`, and `Stop` events run a dedicated installed adapter. `PermissionRequest` is only a candidate signal because it fires before Auto Review decides whether a person is needed; the adapter keeps the session active during automatic review and changes it to `blocked` only after a real approval or structured question dialog appears in that pane. On `Stop`, it also reports `blocked` when the final assistant message contains `?`; every other final message reports `completed --auto-reset`. The Codex-specific lifecycle and prompt recognition stays entirely in the installed hook package; agterm's status runtime only receives the same generic `active`, `blocked`, and `completed` updates as it does from any caller. Re-running the installer upgrades an older agterm-managed Codex hook block and preserves Codex's hook trust records. This also replaces an earlier `notify` script that broadly guessed "waiting on you" from final-message text; the installer removes that old `notify` line for you. The merge parses your config first, so it preserves your comments and layout; if the file already defines its own hooks or isn't valid TOML, agterm leaves it untouched and shows you the block to add by hand instead. Codex requires changed command hooks to be reviewed before they run, so open Codex and run `/hooks` once after installing or upgrading them.

For Pi, the installer copies a bundled TypeScript lifecycle extension to `~/.pi/agent/extensions/agterm-status.ts` when Pi has already created `~/.pi/agent`. It sets `active --blink` when Pi starts work and `completed --auto-reset` only when it settles — after automatic retries, compaction retries, and queued continuations. Pi deliberately has no built-in permission prompt or structured question event, so the extension does not infer `blocked` from its prose. It preserves a same-named extension without agterm's ownership marker; restart Pi or run `/reload` after installing or upgrading it.

For OpenCode, the Linux installer probes the interactive login shell's major version and copies the corresponding
managed entrypoint: `plugins/agterm-status.js` for v1 or `plugins/agterm-v2/tui.js` for v2.
For v2 it respects exported `OPENCODE_CONFIG_DIR` and `XDG_CONFIG_HOME`; v1 keeps `~/.config/opencode`.
An explicitly empty v2 override skips installation.
It uses an existing managed entrypoint
when the CLI cannot be detected.
Preferences offers v1, v2, or skip when the major is unknown; the offline CLI accepts
`integration install hooks --opencode-version v1|v2|skip`.
It preserves unmarked files in either version's destination.
For the legacy v1 plugin: The file exports only the plugin function (OpenCode's legacy loader treats every export as a plugin). OpenCode `session.status` `busy`/`retry` set `active --blink` and remember the sessionID; `idle` clears that id and sets `completed --auto-reset` only when no session remains busy (so a task subagent's busy/idle pair cannot paint completed onto a still-working parent). Permission/question prompts set `blocked`. For a session already reported busy, a turn-ending `session.error` also sets `blocked` and suppresses the following `session.status(idle)` that OpenCode's halt path always publishes — including a sibling session's later idle, since every session of one OpenCode instance drives the same pane and a clean sibling must not erase a failed turn. Abort (`MessageAbortedError`) is ignored so Esc ends on completed, and a context overflow waits for the next event: `busy` means auto-compaction resumed and nothing is reported, while `idle` means the turn really ended and sets `blocked`. Reply/reject events clear blocked with `active --blink`. Deprecated `session.idle` is ignored so it does not double-fire with `session.status(type=idle)`. It preserves a same-named plugin without agterm's ownership marker; restart OpenCode after installing or upgrading it.

A generic bash/zsh/fish `shell/integration.sh` (or `.fish`) covers any agent launched as a shell command: it flags `active` while a command matching `AGTERM_AGENT_RE` runs and `idle` at the next prompt. The default regex matches `gemini`, `cursor-agent`, `aider`, `crush`, and `goose`; Claude Code, Codex, Pi, and OpenCode are excluded by default because their own hooks/extensions/plugins drive finer per-turn state that the coarse process-level `active`/`idle` would only fight. Override `AGTERM_AGENT_RE` before sourcing to change the set. All hooks are no-ops outside an agterm session.

## Troubleshooting

Where the logs and config live, how to read them, and the common problems (a keymap editor that will not open, a custom action that does nothing, missing notifications) are covered in [docs/troubleshooting.md](docs/troubleshooting.md). For a bug, open an [issue](https://github.com/umputun/agterm/issues/new); for a feature request or question, start a [Discussion](https://github.com/umputun/agterm/discussions/new).

## Restore limitations

Restore always reconstructs the window/session structure. Three process-level limitations follow:

1. **Fresh shells** always start a new shell. **Re-run commands** captures each pane's foreground argv on a
   clean quit and starts it again; pipelines and compound shell state cannot be reconstructed, force-quit or
   power loss captures nothing, and entries in `restore-denylist.conf` are skipped. **Live sessions** keeps
   local primary and split processes in zmx daemons and reattaches on the next launch. A reboot removes those
   daemons, so the saved command is recreated instead. Scratch, overlay, and Quick terminals never survive.
   Live mode requires zsh or fish as the password-database login shell, plus bundled zmx and the matching shell integration.
   Per-pane `session restore` overrides remain sticky and readable through `tree`; they are stored as shell
   code, so they must not contain secrets.
2. The saved working directory depends on the `GHOSTTY_ACTION_PWD` callback, which only fires when the shell has Ghostty shell-integration / OSC 7 active (auto-injected for zsh, bash, fish, and nu when the shell-integration resources are present). If the working directory is never reported, a session restores to the directory it was created in.
3. The live working directory is persisted on quit and on every structural change (adding, closing, moving, renaming, or selecting a session), but not on every `cd` — OSC 7 fires on each prompt redraw, so saving each one would thrash the disk. A crash or force-quit therefore loses only the working-directory changes made since the last structural change or quit.

## Related projects

A small ecosystem has grown around agterm. These are independent projects, not maintained here.

**Built on agterm**

- [agterm-linux](https://github.com/melonamin/agterm-linux) by [@melonamin](https://github.com/melonamin) is a Linux port (GTK4/libadwaita) built on the shared, host-free `agtermCore`. The macOS app stays here; the Linux frontend lives in that fork.
- [Rook](https://github.com/jokius/rook) by [@jokius](https://github.com/jokius) is a native macOS terminal fork that takes agterm in a different direction, with features outside agterm's intended scope. Both projects are deliberately opinionated, with different ideas about where a focused agent terminal should stop.

**Reimplementation**

- [agwinterm](https://github.com/yeroo/agwinterm) by [@yeroo](https://github.com/yeroo) is a native Windows terminal for AI coding agents (C#, Win32/Direct2D), an independent from-scratch homage to agterm's design.
- [agterm-win](https://github.com/Dis1092006/agterm-win) by [@Dis1092006](https://github.com/Dis1092006) is an unofficial Windows port (.NET, WinUI 3) that keeps agterm's `agtermctl` commands, `AGTERM_*` variables and `keymap.conf` format.

**Companion tools**

- [agterm-remote](https://github.com/k0nsta/agterm-remote) carries agterm's agent-status colors and pushes to agents running in a remote tmux over SSH.
- [pi-agterm](https://github.com/khanton/pi-agterm) is a pi extension that reports agent status onto agterm's status indicator.
- [agterm-experimental](https://github.com/rashpile/agterm-experimental) collects custom skills and scripts for agterm.

## Attribution

agterm embeds **libghostty**, the terminal engine from [Ghostty](https://github.com/ghostty-org/ghostty) (MIT). It does all the real terminal work: rendering, VT parsing, and shell I/O. agterm builds it from upstream source at a pinned commit via `scripts/setup.sh`, with no fork and no prebuilt binary.

The way agterm drives libghostty's C API from a SwiftUI/AppKit app, under the Swift 6 strict-concurrency toolchain, was learned from [macterm](https://github.com/thdxg/macterm) (`thdxg/macterm`, MIT). The libghostty bridge files (`GhosttyApp`, `GhosttyCallbacks`, `GhosttyResources`, `GhosttySurfaceView`, `WindowAppearance`) are adapted from it and each carries an attribution comment. The model, sidebar, persistence, control channel, and multi-window code are original to agterm.

SwiftUI guidance during development came from the [SwiftUI Agent Skill](https://github.com/AvdLee/SwiftUI-Agent-Skill) by Antoine van der Lee (MIT). Special thanks to [@ksenks](https://github.com/ksenks) for recommending it.

## License

This project is licensed under the MIT License. See the [LICENSE](LICENSE) file for more information.
