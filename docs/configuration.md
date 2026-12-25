# Workspace configuration

Save a plain-text file with a `.yaml` or `.yml` extension. Use spaces for indentation and quote paths containing placeholders. Start with the MRI example in the README. The [development guide](development.md) shows how to generate a synthetic workspace with additional examples.

## Create a workspace from a folder

Run `voxelqc` without a file and open the printed local address. You can start the folder browser in a particular directory with `voxelqc --root /path/to/data`.

1. Browse to the dataset folder and choose **Use this folder and find files**. Discovery reports progress and can be cancelled. It suggests MRI and saved figure paths based on explicit subject, session and run identifiers or repeated folder layouts. It skips hidden entries and linked directories. Browse a linked directory directly when its contents are needed.
2. Name the review task. Select suggestions or enter your own paths, and choose the starting underlay, overlays and view. Add more tasks if needed. Check inferred identifiers and edit the patterns when the folder or filenames have another meaning.
3. Choose **Preview matches** to inspect the exact subject, session and run values and their file paths. Missing images are marked per case. Preview warns if a pattern includes hidden files or linked directories that discovery skipped. Ambiguous path matches are reported using the same discovery rules as a YAML workspace. Correct the definitions and preview again when necessary. If a matched file changes before saving, preview the workspace again.
4. Open **Workspace YAML** to view or download the configuration. Choose **Save and open workspace** to create a YAML file and immediately review the dataset at the same browser address. Existing YAML files are preserved. You can reopen the saved file with `voxelqc /path/to/workspace.yaml` and edit it to add metadata, measurements or other settings.

The folder browser reads paths on the computer running VoxelQC. The data stay in their original locations.

### Edit a local workspace

Open **Config** in the viewer and select **Edit workspace**. The builder loads the current dataset, tasks, paths and starting views. Change the definitions, preview the matched files and select **Save changes** to update the YAML and return to the viewer. **Cancel** returns to the workspace without saving. Use one path per line for alternative filenames.

The editor keeps the other YAML settings, including metadata, flags, ratings, timelines, measurements and Group QC. Edits to a task name or review inputs can create a new review identity. Earlier records remain in the review database and are available under **Review history** in the Cases panel. A name with review history remains associated with its original task. Saving actual changes regenerates the YAML formatting.

## Remote workspace on Narval

The same command can open a workspace whose scans live on Narval. Use an approved cluster account, OpenSSH and OpenSSL on your review computer, and access to Slurm and the dataset. Configure your usual SSH authentication, including multifactor authentication, before starting.

```yaml
dataset:
  root: /project/your-allocation/scans
remote:
  host: your-username@narval.alliancecan.ca
  version: "0.1.1"
  local_port: 8896
  account: def-your-allocation
tasks:
  Anatomy:
    images:
      t1: {name: T1, path: "{subject}/anat.nii.gz"}
```

Run `voxelqc workspace.yaml` from your computer. The launcher checks for the pinned release in a dedicated environment under your cluster home. On the first launch it asks before installing the package from compatible wheels and verifies the installation. Subsequent launches reuse the environment. Choose a release that supports your workspace settings.

The job uses Slurm on a compute node. After discovery finishes, VoxelQC opens the local browser URL through an SSH forward and a mutually authenticated, encrypted session connection. The reviewer uses the same browser features as a local workspace. The scans stay on the cluster.

| Remote option | Behavior |
| --- | --- |
| `host`, `version` | SSH host or SSH config alias and an exact published VoxelQC version. |
| `local_port` | Preferred browser port on the reviewer's computer. Omit it or set 0 for an available port. The CLI `--port` can override it. |
| `account` | Slurm allocation, when your account requires an explicit selection. |
| `time`, `cpus`, `memory` | Slurm wall time, CPU cores and memory. Defaults are 2 hours, 2 CPU cores and the scheduler’s memory allocation. Omit `memory` on clusters that reject explicit memory requests. |
| `work_dir` | Optional absolute, private directory writable from both login and compute nodes. Use it when compute nodes have read-only home directories. |
| `python_module` | Python environment module on the cluster, default `python/3.12`. Set it to the module your cluster provides, or null to use Python already available there. |

Use an absolute dataset root on the cluster. A supplied `--root` also needs to be an absolute cluster path. Set `remote: false` or `remote.enabled: false` to use the normal local launch.

Reopen the same local YAML path with the same dataset root and work directory to resume reviews. The launcher stores the Python environment in `~/.local/share/voxelqc/remote`. By default it also stores staged configurations, reviews and session logs there and caches images under `~/.cache/voxelqc/remote`. Setting `work_dir` puts staged configurations, reviews, sessions and caches under `<work_dir>/.voxelqc/`. Changing it starts a separate review history. Choose persistent storage when available. If only scratch is writable, export reviews before the cluster purges scratch. The local `--state` and `--cache` options apply to local workspaces.

Slurm queue status appears in the terminal while waiting. The terminal also prints the job ID and log path. Keep the command running during review. Ctrl+C cancels the session's Slurm job, removes its session credentials and closes the SSH connection. If the connection drops before cancellation completes, the terminal reports the job ID so its status can be checked on the cluster.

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

When `default_underlay` is omitted, the first declared image starts as the underlay. Set `default_underlay: null` to start without a base. `default_overlays` lists the images checked at startup and defaults to an empty list. Later compatible overlays in YAML draw on top. A task whose images all use fixed paths opens directly without case navigation. Analysis maps and reference images are examples.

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
| `default_display` | `underlay`, `overlay`, `combined`, or `side_by_side`. Named layers also accept `grid` to start in **View separately**. VoxelQC can combine compatible pairs. Differing grids can be viewed separately. |
| `n_slices`, `min_active_percent`, `min_active_voxels` | Automatic axial selection defaults to 10 requested slices, 1% minimum relative activity, and 10 minimum mask voxels. The overlay drives activity for a pair. A binary mask uses voxel counts. |
| `sagittal_mm`, `coronal_mm`, `axial_mm` | Lists of manual positions in millimetres. Labels give the world coordinates of slice centres. An oblique Mosaic follows acquisition planes after canonical orientation. |
| `underlay_cmap`, `overlay_cmap`, `overlay_alpha` | Default to gray, jet, and 0.5 opacity. Matplotlib colormaps and the renderer's `dark_to_bright_red` colormap are supported. |
| `underlay_vmin`, `underlay_vmax`, `vmin`, `vmax` | Underlay and overlay contrast limits. Set both overlay limits together. |
| `signed_overlay`, `signed_threshold`, `signed_max` | `signed_overlay: true` gives negative and positive values separate colors. The threshold hides magnitudes near zero and the optional maximum sets where colors reach full strength. Clear ordinary overlay limits for signed mode. |
| `title`, `dpi` | Mosaic caption and render resolution. Default resolution is 300 DPI. |

Live settings override task defaults. Use **Reset settings** to return to the configured values. Corrupt images and unreadable figures produce errors in the viewer. The renderer validates slice and image size limits before rendering.

## Metadata and Group QC

Workspace-level `metadata` applies across tasks. Put `metadata` inside a task to add a task-specific table. Set `file`, `subject_column`, and any `session_column` or `run_column` needed to identify the table's rows. CSV separates columns with commas. TSV separates them with tabs. Use the exact header spelling. The IDs join as exact text, including leading zeros and spaces. An unmatched or ambiguous key leaves metadata unattached. The optional `columns` list chooses which metrics initially appear in **QC information**. Other fields remain available for display and sorting.

Under `group_qc`, name each table and set `case_task` to the task a linked point should open. The explorer uses that task's metadata, or the workspace metadata when the task has no table. A Group QC entry can also declare separate `metadata`. Its optional `plots` list selects starting metrics, and `group_by` sets the initial grouping column. Numeric metrics and range bounds use a decimal point, such as `0.25`. In categorical columns, text such as `NA` and `None` is a label that can be filtered like other values. Each plot takes a `column` and optional `name`, `unit`, and `description`. Units appear next to labels, and descriptions appear under **Metric help**.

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

Give Group QC entries names distinct from task names. Case tasks sharing a source table and identifier columns share one automatic entry. Every table row can be explored. Clicking a point opens the corresponding scan when the identifiers uniquely match a row and a case in the target task.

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
