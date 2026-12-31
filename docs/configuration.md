# Workspace configuration

Save a plain-text file with a `.yaml` or `.yml` extension. Use spaces for indentation and quote paths containing placeholders. For a first workspace, follow the folder exercise below. The [development guide](development.md) shows how to generate a synthetic workspace with additional examples.

## Create a workspace from a folder

Run `voxelqc` without a file and open the printed local address. You can start the folder browser in a particular directory with `voxelqc --root /path/to/data`.

1. Browse to the dataset folder and choose **Use this folder and find files**. Discovery reports progress and can be cancelled. It suggests MRI and saved figure paths based on explicit subject, session and run identifiers or repeated folder layouts. It skips hidden entries and linked directories. Browse a linked directory directly when its contents are needed.
2. Name the review task. Select suggestions or enter your own paths, and choose the starting underlay, overlays and view. Add more tasks if needed. Check inferred identifiers and edit the patterns when the folder or filenames have another meaning. Optionally [add tables, rating scales or measurements](workspace-builder.md).
3. Choose **Preview matches** to inspect the exact subject, session and run values and their file paths. Missing images are marked per case. Preview warns if a pattern includes hidden files or linked directories that discovery skipped. Ambiguous path matches are reported using the same discovery rules as a YAML workspace. Correct the definitions and preview again when necessary. If a matched file changes before saving, preview the workspace again.
4. Open **Workspace YAML** to view or download the configuration. Choose **Save and open workspace** to create a YAML file and immediately review the dataset at the same browser address. Existing YAML files are preserved. You can reopen the saved file with `voxelqc /path/to/workspace.yaml`.

The folder browser reads paths on the computer running VoxelQC. The data stay in their original locations.

### Edit a local workspace

Open **Config** in the viewer and select **Edit workspace**. The builder loads the current dataset, tasks, paths and starting views. Change the definitions, preview the matched files and select **Save changes** to update the YAML and return to the viewer. **Cancel** returns to the workspace without saving. Use one path per line for alternative filenames.

The editor preserves settings outside the form, including pipeline flags, timelines and existing Group QC definitions. Edits to a task name or review inputs can create a new review identity. Earlier records remain in the review database and are available under **Review history** in the Cases panel. A name with review history remains associated with its original task. Saving actual changes regenerates the YAML formatting.

## Remote workspace on Narval

You can launch remote reviews from Windows, macOS, or Linux. On Windows, run VoxelQC in Command Prompt or PowerShell. It uses the default WSL 2 distribution for SSH and OpenSSL. Check the tools and test your usual cluster sign-in once, replacing the example username and host.

```bat
wsl ssh -V
wsl openssl version
wsl ssh your-username@narval.alliancecan.ca
```

After signing in, type `exit` to return to Windows. Use the same host in the YAML. For local review on Windows, use a local dataset root such as `root: 'D:\study\scans'` and forward slashes in image patterns.

To open a workspace whose scans live on Narval, run `voxelqc workspace.yaml` from your review computer. Use an approved cluster account, OpenSSH and OpenSSL on your review computer, and access to Slurm and the dataset. Configure your usual SSH authentication, including multifactor authentication, before starting.

```yaml
dataset:
  root: /project/your-allocation/scans
remote:
  host: your-username@narval.alliancecan.ca
  version: "0.2.0"
  work_dir: /scratch/your-username/voxelqc
  local_port: 8896
  account: def-your-allocation
tasks:
  Anatomy:
    images:
      t1: {name: T1, path: "{subject}/anat.nii.gz"}
```

Run `voxelqc workspace.yaml` from your computer. OpenSSH handles sign-in and MFA. Keep credentials out of the YAML. The launcher checks for the pinned release in a dedicated environment under your cluster home. If it is missing, the launcher shows the version and destination and asks before installing. Declining leaves the cluster unchanged. Subsequent launches reuse the verified environment. Choose a release that supports your workspace settings and viewer features.

The pinned cluster package supplies the viewer. To use the features in this guide, choose the same version on your computer and in the YAML. Changing the local installation alone leaves the cluster viewer unchanged. If verification finds an incomplete installation, VoxelQC asks before rebuilding it. Reviews stay in the workspace directory.

The job runs on a Slurm compute node. After discovery finishes, VoxelQC opens a local browser URL through SSH and a mutually authenticated, encrypted connection. The dataset stays in its original directory. Your browser receives the requested images, which can include a full 3D scan in Interactive mode. Use a computer approved for viewing those data. The remote worker requests that browsers avoid caching responses. Exports you download are local files.

| Remote option | Behavior |
| --- | --- |
| `host`, `version` | SSH host or SSH config alias and an exact published VoxelQC version. |
| `local_port` | Preferred browser port on the reviewer's computer. Omit it or set 0 for an available port. The CLI `--port` can override it. |
| `account` | Slurm allocation, when your account requires an explicit selection. |
| `time`, `cpus`, `memory` | Slurm wall time, CPU cores and memory. Defaults are 2 hours, 2 CPU cores and the scheduler’s memory allocation. Omit `memory` on clusters that reject explicit memory requests. |
| `work_dir` | Required absolute path to a private cluster directory. Both the login and compute nodes must be able to write there. |
| `python_module` | Python environment module on the cluster, default `python/3.12`. Set it to the module your cluster provides, or null to use Python already available there. |

Use an absolute dataset root on the cluster. A supplied `--root` also needs to be an absolute cluster path. Set `remote: false` or `remote.enabled: false` to use the normal local launch.

Each reviewer uses their own account and `work_dir` with the shared dataset. The launcher stores the Python environment under `~/.local/share/voxelqc/remote`. It stores staged configurations, reviews, session logs and caches under `<work_dir>/.voxelqc/`.

Choose a directory you own where only you can write. An existing `work_dir` with permissions `0755` is acceptable. The `.voxelqc` directories must be accessible only to you. The launcher creates missing directories with private permissions and leaves existing permissions unchanged. Cluster mount aliases above `work_dir` are fine. The work directory itself and the directories VoxelQC uses below it cannot be symbolic links.

The launcher checks permissions and tests writing on the login node before submission and on the compute node before starting the viewer. If either check fails, inspect the path shown in the error on that node. Changing `work_dir` starts a separate review history. Choose persistent storage when available. If only scratch is writable, export reviews before the cluster purges scratch. The `--state` and `--cache` options apply to local workspaces.

Slurm queue status appears in the terminal while waiting. The terminal also prints the job ID and log path. Keep the command running during review. Ctrl+C cancels the session's Slurm job, removes its session credentials and closes the SSH connection. If the connection drops before cancellation completes, the terminal reports the job ID so its status can be checked on the cluster.

### Recover a remote review

1. Keep the original tab open if a save is pending. The status and counts reflect confirmed reviews. Use **Retry save** when the connection returns. Retrying the same change is safe even if the first response was lost. If another reviewer changed the record, compare both versions before deciding which to keep.
2. Check the launcher terminal. While SSH remains connected, VoxelQC retries a failed Slurm status check twice, three seconds apart. The launcher reports a timeout only when Slurm confirms it for this job.
3. If the launcher stopped, copy any pending notes before closing the old tab. Run the printed command again from the same local directory, using the same YAML path, dataset root and `remote.work_dir`. Open the new browser link and check the saved decision and notes. A fresh session can restore only changes that reached the server.

Adding or removing a trailing slash on the dataset root reuses the same review history. If an earlier build already created two histories, VoxelQC warns you and uses the exact path spelling. The two databases stay separate.

## Dataset paths and case IDs

Set `dataset.root` to an absolute path or a path relative to the YAML file. Its default is the YAML file's directory. `voxelqc workspace.yaml --root /path/to/scans` overrides the configured root. A relative `--root` is resolved from the directory where you run the command. Task file paths are relative to the dataset root. An MRI image can also use a bundled reference. Restart VoxelQC after changing the YAML or the dataset's files.

Each key under `tasks` is a task name shown in the viewer. Path placeholders `{subject}`, `{session}`, and `{run}` capture identifiers from the matching file and folder names. For example, `"sub-{subject}/ses-{session}/anat.nii.gz"` captures subject `001` and session `01` from `sub-001/ses-01/anat.nii.gz`. With `"{subject}/{session}/anat.nii.gz"` the captures include `sub-` and `ses-`. Repeating a placeholder in the same pattern requires the same identifier in each position. A YAML list gives alternate paths for the same image. Each task discovers cases from its files, and matching two files to the same role and identifiers is an error.

A subject-level image can serve multiple runs where the identifiers match. A fixed reference image can be shared across cases. Write the exact dataset-relative path, including ordinary filename characters such as brackets. Cases stay available when optional files are missing. Use **Config** in the viewer to check the active YAML and dataset root when a task has no matching assets.

For BIDS filenames, give entities such as `echo` and `acq` their own literal path components. For example, use `"sub-{subject}_task-rest_run-{run}_echo-2_bold.nii.gz"` for the second echo. Use different named image entries for separate echoes you want to inspect in the same case. Keep ID spelling consistent between paths and tables. VoxelQC reports possible Unicode or letter-case mismatches and joins on the exact original strings. [BIDS entity definitions](https://bids-specification.readthedocs.io/en/stable/appendices/entities.html)

### Inventory for large datasets

Set `dataset.inventory` to a UTF-8 inventory file relative to the dataset root. List one dataset-relative path per line, including fixed references and figures. The workspace uses the same case patterns and metadata joins against this list, and opens images when selected. Regenerate it and restart after adding, removing, or renaming assets. If an inventoried file becomes unavailable, the viewer reports the error when opening it.

## MRI and figures

MRI tasks accept 3D and 4D NIfTI-1/2 (`.nii` or `.nii.gz`), including scalar maps with extra length-one dimensions. FreeSurfer scalar volumes (`.mgh` and `.mgz`) need scanner RAS geometry. A mask is a spatial volume. VoxelQC reads 4D runs one frame at a time and generates and caches mosaics from the configured images. Mosaics omit nonfinite values from slice activity and display ranges. Interactive readouts identify NaNs and infinities at their original coordinates.

Define MRI inputs under `images`. Give each entry a stable ID, a display `name`, and either a `path` or a built-in `reference`. Use the IDs to select which image starts as the underlay and which ones start as overlays.

Stacked images require compatible coded coordinate spaces, overlapping fields of view, and spatial units set to millimetres. Different voxel grids within that space are resampled onto the base image using nearest-neighbor sampling. Select **View separately** when coordinate spaces or units are incompatible, or when coded transforms disagree. Image headers must describe the same physical space for resampling to be meaningful. Anatomical registration requires a registration transform.

```yaml
tasks:
  Anatomy:
    images:
      t1:
        name: T1
        path: "{subject}/anat.nii.gz"
      mask:
        name: Brain mask
        path: "{subject}/mask.nii.gz"
    default_underlay: t1
    default_overlays: [mask]
```

When `default_underlay` is omitted, the first declared image starts as the underlay. Set `default_underlay: null` to start without a base. `default_overlays` lists the images checked at startup and defaults to an empty list. With an underlay selected, an explicit `default_display: underlay` clears these checks on startup and reset. Later compatible overlays in YAML draw on top. A task whose images all use fixed paths opens directly without case navigation. Analysis maps and reference images are examples.

To convert an older YAML task, move its former `underlay` path to `images.t1.path` and its former `overlay` path to `images.mask.path` in the example above. If the names describe different images, use IDs and display names that match those sources. Move any separate `mask` field into its own entry, and update timeline keys to refer to their image IDs. Set the starting selections with `default_underlay` and `default_overlays`. The Viewer can reassign the roles. An image entered as a mask is selected as a layer, with its own visibility controls.

### Built-in MNI152 reference

`voxelqc --demo` opens the bundled **ICBM MNI152 nonlinear 2009c asymmetric T1 at 2 mm** and its matching brain mask. It also includes a separate set of synthetic QC cases with linked Group QC. To use the reference in your own workspace, select it with `reference` in an image entry. This example opens a case-specific warped map with the built-in T1 as its starting underlay.

```yaml
tasks:
  Registration review:
    images:
      template:
        name: MNI152 2009c asymmetric, 2 mm
        reference: mni152-2009c-asym-2mm
      warped:
        name: Warped image
        path: "{subject}/warped.nii.gz"
    default_underlay: template
    default_overlays: [warped]
```

Use `mni152-2009c-asym-2mm-mask` to select the matching mask. References are installed with the wheel and resolve independently of `dataset.root` or `dataset.inventory`. Use the same template space as your registration pipeline. Compatible images on differing grids can stack using display resampling. [TemplateFlow source and license](https://www.templateflow.org/templates/MNI152NLin2009cAsym/)

Use a `figures` task to open saved PNG, JPEG, or SVG images. Each entry has a `path` and optional `name`. Each figure can have its own case pattern. Use `scope: cohort` with fixed figure paths for dataset-level figures.

```yaml
tasks:
  Motion plots:
    figures:
      - name: Estimated motion
        path: "{subject}/{session}/{run}/motion.svg"
  Cohort overview:
    scope: cohort
    figures:
      - path: qc/cohort_summary.png
```

You can also include the same `figures` list inside an MRI task. The **Supporting figures** panel opens the associated saved images below the scan in either Mosaic or Interactive mode.

```yaml
tasks:
  Functional review:
    images:
      raw: {name: Raw BOLD, path: "{subject}/{session}/{run}/raw.nii.gz"}
      processed: {name: Processed BOLD, path: "{subject}/{session}/{run}/processed.nii.gz"}
    figures:
      - {name: Motion trace, path: "{subject}/{session}/{run}/motion.png"}
      - {name: Carpet plot, path: "{subject}/{session}/{run}/carpet.svg"}
    default_overlays: [processed]
    default_display: grid
```

The MRI images determine which cases exist. Supporting figures follow their declared case identifiers, including shared subject-level figures where the path specifies only a subject. Missing or unreadable supporting figures have their own status and the scan remains reviewable. For an MRI task with fixed image paths, use fixed supporting figure paths as well.

### View and rendering settings

| Setting | Behavior |
| --- | --- |
| `default_mode` | `mosaic` (default) or `interactive`. An explicit Mosaic or Interactive choice follows the reviewer across MRI tasks for the current workspace session. |
| `default_display` | `underlay`, `overlay`, `combined`, or `side_by_side`. With one underlay and one checked overlay, `side_by_side` links navigation when their grids match. Other selections open in independent panes. Use `grid` for named images to keep the panes independent even when the grids match. |
| `n_slices`, `min_active_percent`, `min_active_voxels` | Named images use the base or linked reference image for stable axial positions (10 requested slices, 1% minimum relative activity). If all selected slices miss an overlay, choose a manual position. Only legacy pairs use overlay activity or an explicit selection mask with a minimum voxel count (default 10). |
| `sagittal_mm`, `coronal_mm`, `axial_mm` | Lists of manual positions in millimetres. Labels give the world coordinates of slice centres. An oblique Mosaic follows acquisition planes after canonical orientation. |
| `underlay_cmap`, `overlay_cmap`, `overlay_alpha` | Default to gray, jet, and 0.5 opacity. Matplotlib colormaps and the renderer's `dark_to_bright_red` colormap are supported. |
| `underlay_vmin`, `underlay_vmax`, `vmin`, `vmax` | Underlay and overlay contrast limits. Set both overlay limits together. |
| `signed_overlay`, `signed_threshold`, `signed_max` | `signed_overlay: true` gives negative and positive values separate colors. The threshold hides magnitudes near zero and the optional maximum sets where colors reach full strength. Clear ordinary overlay limits for signed mode. |
| `title`, `dpi` | Mosaic caption and render resolution. Default resolution is 300 DPI. |

Live settings override task defaults. Use **Reset settings** to return to the configured values. Corrupt images and unreadable figures produce errors in the viewer. The renderer validates slice and image size limits before rendering.

## Metadata and Group QC

To plot an existing CSV or TSV, give it a name under `metadata` at the top level of your workspace. **Group QC** picks it up automatically. For example, add this block beside `tasks` to share one participant table across all case tasks.

```yaml
metadata:
  Participants:
    file: participants.csv
    subject_column: participant_id
```

Put the file under the dataset root. Map identifiers to the exact column headers. Keep IDs as text, including spaces and leading zeros. A visit called `01` does not match `1`. Use a comma between CSV fields and a tab between TSV fields.

| One row describes | Columns to map | Scans that receive its values |
| --- | --- | --- |
| A participant | `subject_column` | All their visits and runs |
| A visit | Also `session_column` | All their runs at that visit |
| A run within a visit | Also `run_column` | That exact run |

For a dataset with runs and no sessions, map subject and run. If run numbers repeat across visits, include `session_column` to distinguish them. Otherwise one row for run `01` applies to every visit with that run number for the participant.

Limit a table to specific tasks with `tasks: [Functional]`. Use `metric_details` only when a field needs a display name, unit or description. All the columns are available without these labels. Use **Choose columns** in the viewer and **Visible columns** in Group QC.

### Example with two visits and six scans

Save this as `workspace.yaml` in the dataset folder. Participant `001` has visits `01` and `02`. Each has one T1 acquisition in `anat/01/` and two BOLD runs in `func/01/` and `func/02/`. The T1 path uses `{run}` for its acquisition ID, so another T1 can be added later. The optional `metrics` blocks say which measurements to calculate from the scans.

```yaml
dataset:
  root: .
tasks:
  Anatomy:
    images:
      t1: {name: Anatomical T1, path: "{subject}/{session}/anat/{run}/t1.nii.gz"}
      mask: {name: Brain mask, path: "{subject}/{session}/anat/{run}/mask.nii.gz"}
    default_underlay: t1
    default_overlays: [mask]
    metrics:
      Brain mask: {type: mask, image: mask}
  Functional:
    images:
      bold: {name: Processed BOLD, path: "{subject}/{session}/func/{run}/bold.nii.gz"}
    metrics:
      Temporal: {type: temporal, image: bold}
metadata:
  Participants:
    file: participants.csv
    subject_column: participant_id
  Anatomical QC:
    file: anatomical.csv
    subject_column: participant_id
    session_column: visit
    tasks: [Anatomy]
    metric_details:
      expert_rating: {name: Expert rating, description: Assessment of the T1 at this visit}
  Functional QC:
    file: functional.csv
    subject_column: participant_id
    session_column: visit
    run_column: run
    tasks: [Functional]
    metric_details:
      mean_fd: {name: Mean motion, unit: mm, description: Mean framewise displacement}
```

The three example tables go beside the YAML.

**`participants.csv`**

```csv
participant_id,site,age
001,North,31
```

**`anatomical.csv`**

```csv
participant_id,visit,expert_rating
001,01,2
001,02,3
```

**`functional.csv`**

```csv
participant_id,visit,run,mean_fd
001,01,01,0.1
001,01,02,0.7
001,02,01,0.2
001,02,02,0.8
```

Run `voxelqc workspace.yaml`. In **Group QC**, use **QC table** to switch between these views. Select **Compute metrics** in Anatomy and Functional QC to fill in the calculated columns.

| QC table | Rows | What to plot |
| --- | ---: | --- |
| Participants | 1 | Age once per participant |
| Anatomical QC | 2 | Expert rating once per visit |
| Anatomy | 2 | Brain mask volume per T1, alongside the visit rating |
| Functional QC | 4 | Imported mean motion against calculated mean tSNR for each run |

The identifiers in the paths and tables determine which measurements belong together. Adding a second T1 in `001/02/anat/02/` increases Anatomy to three scans. Both T1s at visit 02 show rating 3. Plot the original **Anatomical QC** table to count that rating once. The same rule applies to Functional ratings keyed by participant and visit when several runs share one rating.

**Functional QC** combines the CSV and measurements because exactly one table for this task uses the same identifiers as its cases. A run found only in the CSV has blank calculations and **Scan missing**. A run found only on disk has blank imported values and **No CSV match**. Duplicate or incomplete keys block links from the affected rows. Disputed values stay blank. Check the match counts and examples under **Data source** or in the builder preview. The original files stay unchanged.

1. Select participant `001` in **Participants**. In **Row details**, choose Functional, visit 02, run 01 to open that specific scan.
2. To review all six, filter **Build a review queue** by `participant_id` equal to `001`. Click **Apply filter**. Choose **Functional** for four runs or **Select all** for all six scans. Check the preview and choose **Start all** or **Start unreviewed**.
3. To review the two higher-motion runs, open **Functional QC**, select `mean_fd` and **Numeric range**, set **Minimum** to `0.5` and apply the filter. Only run 02 of each visit matches. This example threshold is your filter. **Group by** changes how the chart is drawn, while a queue chooses which scans to visit.

### Measurements generated from MRI images

An MRI task can opt in to calculations with `metrics`. Each named measurement specifies a type and the IDs of the configured images.

```yaml
tasks:
  Functional QC:
    images:
      bold: {name: Processed BOLD, path: "{subject}/{session}/bold.nii.gz"}
      mask: {name: Brain mask, path: "{subject}/{session}/mask.nii.gz"}
      reference: {name: Reference mask, path: reference_mask.nii.gz}
    metrics:
      Image statistics: {type: image, image: bold, mask: mask}
      Brain coverage: {type: mask, image: mask}
      Mask agreement: {type: overlap, images: [mask, reference]}
      Temporal quality: {type: temporal, image: bold, mask: mask}
```

| Type | Input and measurements |
| --- | --- |
| `image` | One 3D or 4D image. Dimensions, frames, spacing, orientation, finite and nonfinite sample counts, mean, population standard deviation, minimum and maximum. A single 3D volume also has median and interquartile range. |
| `mask` | One 3D binary mask (0 and 1). Active voxel count and physical volume in mL. |
| `overlap` | Two 3D binary masks. Dice, Jaccard and the volume of the second minus the volume of the first in mL. Two empty masks have undefined Dice and Jaccard. |
| `correlation` | Two registered 3D images of the same contrast. Pearson correlation and the count of paired finite voxels. |
| `temporal` | One 4D image. Mean voxelwise tSNR (temporal mean divided by sample standard deviation, using complete finite time series with positive variance), mean and maximum DVARS (RMS of intensity differences between successive frames over paired finite samples), and the number of eligible voxels and frame pairs. |

The optional `mask` image restricts image, correlation and temporal measurements to its active region. Otherwise all voxels are considered, including background. Intensity statistics use the original scaled image units. Spatial comparisons and region masks require identical voxel grids, compatible coded transforms and matching world coordinates. Register and resample the files before doing these calculations when necessary. Display resampling does not change the measurement inputs.

Open the generated table in **Group QC** to start calculation. Unavailable inputs, undefined metrics and their reasons appear in the result table. Measurements are descriptive, and reviewer decisions remain independent of their values. Imported CSV or TSV metadata can be used alongside the generated columns.

Generated tables and their CSV exports include the identifiers used in the task paths. A subject-only task needs just `subject`. If a task uses a mix of paths, a missing session or run stays blank for the individual case.

### Compatibility with earlier workspaces

Existing files can still use a single `metadata` block with `file` and identifier mappings at workspace or task level. A legacy `columns` list selects the initial fields in **QC information**. A legacy `group_qc` entry can name a view, link it to a `case_task`, provide its own `metadata`, choose initial `plots` or set `group_by`. Give these entries names distinct from the tasks. For example, this older definition still works.

```yaml
tasks:
  Review BOLD:
    images:
      bold: {name: BOLD, path: "{subject}/bold.nii.gz"}
    metadata:
      file: qc/functional.csv
      subject_column: participant_id
      columns: [mean_tsnr, motion]

group_qc:
  Functional:
    case_task: Review BOLD
    plots:
      - column: motion
        name: Mean motion
        unit: mm
        description: Mean displacement across the run
      - column: mean_tsnr
        name: Mean temporal SNR
```

## Pipeline flags and manual ratings

```yaml
tasks:
  Functional review:
    images:
      bold: {name: BOLD, path: "{subject}/{session}/{run}/bold.nii.gz"}
    flag_list: qc/pipeline_flags.csv
    flag_reasons: [Head motion]
    ratings:
      motion:
        name: Head motion
        choices: [{score: 0, label: None}, {score: 5, label: Mild}, {score: 10, label: Severe}]
      coverage:
        choices: [Complete, Partial]
```

The optional `flag_reasons` list supplies labels for manual Flag details. `flag_list` accepts a dataset-relative CSV or TSV of cases already identified by a person or pipeline. It requires a `subject` column. Add `session` or `run` to narrow a row to an exact visit or run. Optional `reason` and `note` fields appear under **Pipeline flagged**. A blank session or run leaves that identifier unrestricted. Restart VoxelQC after replacing the source list. Reviewer decisions and notes are saved separately. The export includes `pipeline_flagged` and the matching entries in `pipeline_flags`.

```csv
subject,session,run,reason,note
001,visit-A,02,Head motion,Inspect the middle of this run
002,,,Coverage,Check available runs
```

Check **Config** for **Input matches at startup**. One flag row can cover several scans, and several rows can refer to the same scan. The summary counts source rows and distinct cases separately. For example, run `1` does not match `01`. **Show examples** lists up to three examples per issue, counting data rows from 1 after the header. Matching never changes an identifier or a review decision.

For supporting figures and timelines, compare missing links with unlinked files. A missing link means a discovered case has no matching report for that role. An unlinked file matched the path pattern but was never assigned to a case. A shared report can serve several cases. These checks cannot detect a person missing from every source.

**Ratings** appears beside **Pass** and **Flag** only on tasks that define criteria. Use one scale format for each criterion. Choices can be text such as `[Complete, Partial]`, numbers such as `[5, 10]`, or score and label pairs. **Unscored** clears that criterion. Zero is a valid score. Ratings save to the current case independently of review status. Exports include `rating.<criterion>.score` and/or `rating.<criterion>.label`.

## Per-volume QC timelines

```yaml
tasks:
  Functional review:
    images:
      bold: {name: BOLD, path: "{subject}/{session}/{run}/bold.nii.gz"}
    default_mode: interactive
    timeline:
      bold:
        file: "{subject}/{session}/{run}/measurements.tsv"
        frame_column: volume
        frame_base: 0
        traces:
          - {column: displacement, name: Displacement, units: mm}
          - {column: censored, name: Censored frames, kind: marker}
```

A timeline path must match the case identifiers. Use the named image ID under `timeline` for tasks with `images`. With `frame_column`, indices must be unique and within the series. The `frame_base` defaults to `1`. Without `frame_column`, supply one row per image frame in order. Blank, `NA`, `N/A`, `NaN`, and `null` appear as gaps. Markers appear for nonzero numbers or `true` values. Use `figures` to show an existing carpet plot. Group QC uses a separate table with one row per cohort observation.
