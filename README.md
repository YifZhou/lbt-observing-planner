# LBT Observing Planner

**LBT Observing Planner** helps observers at the Large Binocular Telescope turn an OSURC target list into a schedule for the night. Compare program priorities and visibility, find visits that fit a gap, and track completed exposures and remaining visits across nights. The planner builds on Prof. Mark Whittle's original LBTO planning spreadsheet.

Run the [Mac app](#macos-app) or [start a local server](#run-locally) and open the planner in a browser. Both store each run on your computer. Once you have downloaded a catalog and its program READMEs, you can plan offline.

![LBT Observing Planner target-planning interface](docs/observing-planner-overview.png)

## What's new in [v0.2.2](https://github.com/YifZhou/lbt-observing-planner/releases/tag/v0.2.2)

- **Plan a night.** Find targets that fit a UT interval, add repeat visits and overheads, and compare saved plans against dawn or a custom handover time.
- **Track observations.** Log actual times, exposures, and partial visits. Exchange files now carry saved plans, the observing log, and duration overrides.
- **Import targets.** A progress bar tracks OSURC target rows and README downloads. Target-specific README ranks take precedence over OSURC scores. Your manual ranks take precedence over both.
- **Compare the sequence and sky.** On either the Altitude or Sky panel, **Expand** uses the Alt-Az space. Choose **Restore** to return directly to all three panels or **Full width** to fill the row. The sky plot stays square as you resize it. **Up above** defaults to 30°.
- **Reopen a busy run.** If another copy has a saved run open, the Mac app opens it read-only. Close the other copy and choose **Retry editing** to load its last save.

## macOS App

[Download v0.2.2 for Apple Silicon](https://github.com/YifZhou/lbt-observing-planner/releases/download/v0.2.2/LBT-Observing-Planner-0.2.2-macOS-arm64.zip) · [SHA-256 checksum](https://github.com/YifZhou/lbt-observing-planner/releases/download/v0.2.2/LBT-Observing-Planner-0.2.2-macOS-arm64.zip.sha256)

Extract the ZIP and move **LBT Observing Planner.app** to Applications. The app targets macOS 13 or later, bundles Python, and runs the planner in its own window. **Update from OSURC** needs an internet connection. If Chrome is unavailable, Selenium Manager can download Chrome for Testing and its driver on the first refresh.

The app is ad-hoc signed. If macOS blocks the first launch, verify the ZIP against the release's SHA-256 file, then use **System Settings → Privacy & Security → Open Anyway** after attempting to launch. [Apple's first-launch instructions](https://support.apple.com/en-us/102445)

Use **File → Open or Create Run** to switch runs. From v0.1.2 onward, use **File → Change Run Folder** to choose a data folder or its `runs/` subfolder. The app remembers that location and opens runs there in place. To use runs from a source checkout, choose its project folder and stop any source planner server using the same run first.

**File → Show Runs in Finder** opens the current location. **File → Use Default Run Folder** returns to `~/Library/Application Support/LBT Observing Planner/runs/`. You can exchange status with collaborators through **Export exchange file** and **Import file**.

## Scheduling and handoff

Use the same version on both sides of a handoff. **Export exchange file** includes the current schedule, saved plans, observing log, manual targets, target notes, statuses and ranks. Older versions can silently drop repeats and ignore duration overrides. Keep a backup of the run before opening it in an older version. An exchange needs a matching catalog on the receiving machine. The planner rejects unmatched scheduled targets.

**Plan date** and **Plan time** control the plots and target metrics. The live clocks show the current time. **Follow now** follows the clock while you work and pauses during input. Changing the cursor stops following. Drag the bar below the plots or use **Hide plots** to make room for the table. **Columns** controls which columns follow the frozen name and status.

## Features

- Import OSURC target lists and program readmes for LBC, LUCI, MODS, PEPSI, and SHARK-VIS.
- Filter targets by name, program, status, coordinates, and observing flags.
- Inspect altitude, azimuth, Moon position, and twilight over a 14-hour window centered on LBT midnight.
- Select targets from the sky map and follow their priority colors and sequence numbers.
- Plan a sequence with visit durations, overheads, and editable target positions.
- Save target notes and observing status per run, and exchange status files with collaborators.
- Estimate atmospheric dispersion and slit losses for the selected target.

## Repository Contents

```text
lbt_observer_app/server.py                  Local HTTP server and data loader
lbt_observer_app/lbt_selenium_extractor.py    OSURC queue scraper
lbt_observer_app/static/                    Browser UI
runs/<name>/                                Local state, targets, and readmes
reference/                                  Local observing reference material
requirements.txt                           Optional scraper dependencies
tests/                                      Catalog and browser-logic regression tests
```

Generated target files, downloaded readmes, local run state, workbook files, and macOS/editor files are ignored by git.

## Installation

Use a standalone environment. Do not install scraper dependencies into a shared system Python.

### Option 1: venv

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### Option 2: conda

```bash
conda create -n lbt-planner python=3.11
conda activate lbt-planner
python -m pip install -r requirements.txt
```

The local web app itself uses only the Python standard library. The packages in `requirements.txt` are needed for the Selenium scraper:

- `selenium`
- `requests`

Selenium 4.6 and later includes Selenium Manager. In a normal online local environment, Selenium Manager discovers, downloads, and caches the needed browser driver automatically. Manual ChromeDriver installation should not be needed.

On locked-down machines, offline systems, or managed observatory computers, you may still need to preinstall an approved browser and driver through the local system administrator.

## Run Locally

Choose a run name and start the server from the repository root.

```bash
python3 lbt_observer_app/server.py --run 2026b-run01 --port 8765
```

Open [the planner](http://127.0.0.1:8765/), select a time in the night you want to plan, and click **Update from OSURC**. The browser shows the active run next to the save status. The server uses the same Python environment for the scraper, so launch it from the environment where you installed the optional dependencies.

Each named run stores its `state.json`, target files, and downloaded readmes in `runs/<name>/`. Git ignores the entire `runs/` directory. Use the same name to resume a run, or a fresh name to start another run from the same checkout. Run names start with a lowercase letter or digit and can contain up to 40 lowercase letters, digits, hyphens, or underscores.

To switch runs on the same port, stop the server with `Ctrl+C`, start it with the new run name, and reload the browser. After Python changes, restart with the current run name and reload the browser. Only one server can edit a named run at a time. Add `--preview-if-busy` to inspect a saved run read-only while another server is editing it. Launching without `--run` opens the legacy workspace in `runs/_legacy/`. Existing checkouts can still open data in the previous layout when the corresponding new run folder is absent.

## Typical Workflow

1. Start the local server.
2. Open the app in a browser.
3. Click **Update from OSURC** to import the selected night.
4. For files generated outside the app, place them in the active run's data folder and click **Refresh local files**.
5. Select an instrument.
6. Review targets, warnings, altitude curves, sky locations, and readmes.
7. Add targets to the sequence.
8. Use the sequence timeline during the night.
9. Mark observed targets as **Observed**.
10. Export an exchange file when sharing status with collaborators.

### OSURC refresh and priorities

**Update from OSURC** uses the Tucson evening date of the selected LBT night. The confirmation shows the date in MST. A failed or empty scrape leaves the last successful catalog in place. **Refresh local files** reloads saved target and readme files without contacting OSURC.

Manual ranks take precedence, followed by target-specific README ranks and finally OSURC scores. Explicit High, Medium and Low levels map to P1, P2 and P3. Numeric ranks retain their values, including P0. **Multi** marks conflicting or setup-specific ranks and **Grid** marks time-dependent priorities. Check the selected target details and README before assigning one rank to such a target. The original score remains in the local catalog.

The default priority sort puts program and manual ranks in ascending order, followed by raw OSURC scores in descending order. Fresh imports update the upstream values and preserve manual priority overrides. The sky-map key shows the rank colors, with raw OSURC scores and targets without a rank shown in gray.

### Sequence panel

Queue a target with **Q** or the **Queue** button. Set the sequence start, or use **Use selected** to start at the time cursor. Use **Repeat** for another visit. **+ Overhead** inserts a 30-minute block with editable minutes and a name. **Table** shows the dated schedule in UT. **Copy schedule** includes overheads, times and checks. **Copy queue** copies only names.

Visit minutes apply to every occurrence of a target, including saved plans. Editing a duration creates an override. **Use catalog** restores the source value when available. Older saved durations that differ from the corresponding local input are marked as legacy overrides. Check those values when upgrading. Unset visits use a flagged 15-minute estimate and are excluded from the finder. Short positive visits keep their entered duration.

Choose astronomical or nautical dawn for the night of the sequence start, or enter a custom cutoff in the display zone. Use a custom cutoff for a prescribed handover. The schedule shows the finish and time left or overrun. The planner checks each visit at both endpoints and at intervals of at most one minute for visits up to 24 hours. It checks the continuous HA window separately. Red warnings do not prevent scheduling.

**Find targets that fit** searches the active instrument over a UT interval up to 24 hours. It tries one-minute starts and the latest possible start. Results use the duration, 30–85° altitude, airmass ≤ 2, solar limit, HA window and recognized Moon limit. The finder ignores targets missing from the latest snapshot. It sorts by priority, warnings and minimum altitude. Select a result to move the cursor. Allow for any additional overheads and check program instructions before queuing.

**Plans** saves named alternatives with sequence start, order, overheads and cutoff. Loading one replaces the working queue. **Undo** restores up to 40 recent queue, duration, priority, status, plan and log edits in this session. Reloading, refreshing and importing clear the history.

**Log visit** records actual UT times, completed exposures, remaining visits and setup notes. Save a start and resume from **Observing log**, or enter both times together. Partial visits remain queued. Completing a visit removes that occurrence and leaves the target partial if repeats remain. **Done** is a status shortcut and does not generate an actual observing interval. Removing the leading block preserves the next planned start. Use **Use selected** to reschedule after a delay.

Each sequence entry shows its target and program. Edit the queue number and press **Enter** to move a target to that position. The numbers count targets, so the overhead entries stay in their sequence slots during this type of move. You can also drag entries or use the **Up** and **Down** buttons.

The **Sequence** mode in the Altitude panel shows visit bars over the night. Each sequence plot sizes its label column to the names it displays. Long Gaia and 2MASS IDs show their first 11 and last three characters separated by `...`. Hover over a bar for the full name and visit duration, or click it to select the target. The dashed curve in the larger plot shows the altitude of the target scheduled at the time cursor. Its full name appears when the curve is drawn.

## Keyboard Shortcuts

Shortcuts are inactive in input fields and dialogs. Q, D and T require a visible selected row. Q and D act on the first queued occurrence.

```text
Q        Queue or unqueue selected target
D        Mark selected target observed
T        Return selected target to todo
J / Down Select next visible target
K / Up   Select previous visible target
```

## Target Filters

The search box matches text without regard to case. Use `|` for alternatives and prefix a term with `-` to exclude matching rows. Coordinate filters and exclusions apply to the full query.

```text
nd | uva
nd | uva -osu dec<45
ra>=8 ra<14
dec>-5
```

RA constraints are in hours. Dec constraints are in degrees.

The **Up at cursor** filter and the Run count share the configurable altitude threshold, initially 30°. Explicit Observed and Skip filters override Hide done.

The **Flags** filter can show targets with any warning, no warning, or specific warning classes such as airmass, Moon, HA, or below-horizon flags.

## Calculations

The planner uses the LBT location by default:

```text
Latitude  = 32.7013 deg
Longitude = -109.8891 deg
Elevation = 3269 m
```

Altitude and hour angle use a sidereal-time calculation and standard spherical astronomy formulae. Airmass uses the Kasten-Young approximation. Moon illumination is computed from the Sun-Moon elongation. Atmospheric dispersion follows the formula used in Prof. Whittle's planner, with the LBT elevation and a fixed 2 C atmosphere assumption.

The **HA** warning uses the published hour-angle windows when available. **ΔT** estimates the time remaining after the planned visit, measured to the end of the current allowed window. For targets without a window, the calculation uses HA = +3 hours as a planning cutoff.

The planner treats target RA and Dec as supplied. It does not propagate proper motion or precess coordinates. Offline checks compare against apparent coordinates of date with no atmospheric refraction. The simplified geocentric Moon model can differ from topocentric values by more than a degree. Verify borderline limits independently. An advisory flags a margin within 2.5° above a parsed limit when the Moon is above −6°. This margin is a screening aid, with no guarantee on maximum error.

The Moon warning combines Moon illumination, Moon altitude, and target-Moon separation. If a readme contains a minimum Moon angle requirement in recognizable text, that limit is also used.

## Data Privacy

Keep run data, downloaded readmes, exchange files, and observing documents out of commits. These files can contain active program details and observing status. Store them under `runs/`, which Git ignores.

## Development Notes

To build the macOS ZIP on a Mac with the Xcode command-line tools, use a clean native Python environment and install the packaging dependency:

```bash
python -m pip install -r requirements.txt 'pyinstaller==6.22.3'
bash macos/build.sh 0.2.2
```

The build generates the icon from `macos/MakeIcon.swift` and puts the signed ZIP and checksum in `dist/`. Set `PYTHON` to a specific interpreter or `OUTPUT_DIR` to another output folder.

Run the syntax checks and regression tests from the repository root.

```bash
python3 -m py_compile lbt_observer_app/server.py lbt_observer_app/lbt_selenium_extractor.py
node --check lbt_observer_app/static/app.js
node --check lbt_observer_app/static/planning.js
python3 -m unittest discover -s tests
node --test tests/target_logic.test.js
```

Run the Python tests in the scraper environment to include the Selenium fixtures. Run `python3 -m unittest discover -s tests -p test_astronomy.py` in an environment with Astropy and Node for offline numerical comparisons. The 2026 sample requires an IERS table extending through December 2026.

No build step is required. The server serves static HTML, CSS, and JavaScript directly.
