// Copyright 2026 The Hephaestus Authors
// SPDX-License-Identifier: Apache-2.0
//
// Every human-facing string in the workspace, in one module.
//
// INTERFACE.md §3, clean-room hygiene, inherited verbatim: "All workspace copy
// is invented and lives in one module (`web/src/copy.ts`) so a reviewer can
// audit it in one file." No identifier, filename, or string here names another
// product, and no test asserts any of these strings — assertions are on fields
// and information content (§3), never on wording.
//
// Two vocabulary rules are load-bearing rather than stylistic:
//
// * §13.2: the bare word "publish" never appears in UI text. Two different
//   operations are called "publish" inside G5 itself — a build becoming
//   `current`, and a git tag — and the workspace names both: **"Make current" /
//   "current build"** for the artifact axis, **"Tag release"** for the git axis.
// * §4.4 / §6.3: a weak or absent answer says *why* it is weak. Silence never
//   reads as a pass, and a blank field never stands in for "not known".

export const copy = {
  models: {
    label: "Session model", choose: "Choose model", search: "Search provider or model",
    proposed: "Proposed default", choice: "New-session choice", current: "Current model",
    saved: "Saved selection (not active)", none: "Selection required",
    text: "Text only", images: "Text + images", unknownCapability: "Capability unknown",
    checking: "Checking session model…",
    changing: "Changing model — Send is blocked until confirmed.",
    busy: "Model selection is disabled until the current turn and cleanup finish.",
    uncertain: "Model selection is uncertain. Choose explicitly to reconcile before sending.",
    readFailed: "Could not confirm the session model. Send is blocked; check again.",
    catalogFailed: "Could not load configured models.", catalogLoading: "Loading configured models…", unavailable: "Unavailable",
    noMatches: "No matching configured models.", done: "Done", retry: "Check again",
    local: "Available means locally configured, not a live provider test.",
    lost: "Model change was not confirmed. Checking state; the write will not be retried.",
    changed: "The session model changed. Review it before sending again.",
    currentLabel: "Model for this conversation", newLabel: "Model for this new conversation",
    addProvider: "Add provider", manageProviders: "Manage providers",
    create: "Create conversation", createTitle: "New conversation", cancel: "Cancel", creating: "Creating conversation…",
    reasons: {
      model_unknown: "Not supported by the configured runtime",
      provider_unknown: "Provider is not configured in the runtime",
      model_not_configured: "Not declared for this project",
      model_unavailable: "Not currently eligible in the configured runtime",
      selection_required: "Choose a model before sending",
      model_selection_uncertain: "Choose explicitly to reconcile the previous change",
    } as Readonly<Record<string, string>>,
  },
  app: {
    /** The product name. Used in the document title and the header. */
    name: "Hephaestus",
    tagline: "workspace",
  },

  /** §2.2: with no token the app renders one absence panel. */
  noToken: {
    /**
     * The panel has TWO states and names both (§2.2, amended 2026-09-05).
     *
     * The two-valued absence (`api/token.ts::TokenAbsence`) reached the data
     * attribute and the body and never the heading, because there was no
     * heading string for the second one — so a rejected token rendered "No
     * workspace token" over a paragraph saying the token this page holds was
     * not accepted, two opposite claims about one state with the heading read
     * first (J-web-stream-10). Both strings are now derived from ONE branch in
     * `NoToken.tsx`, so a half-update is unrepresentable.
     *
     * The two states share no string except the invitation to paste: the
     * guidance below (start the server, open the address it prints) serves both
     * and is unconditional.
     */
    title: "No workspace token",
    rejectedTitle: "Workspace token not accepted",
    body:
      "This page has no token held, so it cannot talk to the workspace API. " +
      "Start the server in the project directory and open the address it prints — " +
      "the token travels in the URL fragment and is never sent to any other host.",
    command: "heph serve --web",
    hint: "The printed address looks like http://127.0.0.1:8760/#t=…",
    paste: "Workspace token",
    pasteInvalid: "That does not look like a #t= address or a token.",
    apply: "Hold this token",
  },

  /**
   * §3.13.4 skip links. They land on the canvas (`#stage`) and the composer
   * (`#composer`) so Tab does not have to walk the rail and overlay chrome.
   */
  skip: {
    links: "Skip links",
    stage: "Skip to stage",
    composer: "Skip to composer",
  },

  header: {
    project: "Project",
    /** The unit readout doubles as the display-unit cycle (2026-09-20). */
    unitCycle: (next: string): string => `Read lengths in ${next}`,
    /**
     * `branch` and `head` used to live here. §13.1 puts the git axis on the rail
     * and the artifact axis in the header, and the header was reporting both —
     * so the two words moved to `rail.branch` / `rail.head` with the working
     * tree they belong to.
     */
    pin: "Artifact pin",
    buildState: "Build",
    /**
     * The `stale` chip's title (audit-2026-09-04 B-5). The word alone says the
     * build is behind; the title says WHAT moved, because `stale_inputs` is a
     * server field and the operator's next action differs by which input it
     * names — an edited script means rebuild, a changed project parameter means
     * the value they just moved is not in this artifact.
     *
     * Named inputs are the server's closed vocabulary (`BUILD_INPUTS`), joined
     * verbatim: the client does not translate, re-word or re-order a server
     * fact (§1).
     */
    buildStateStale: (inputs: readonly string[]): string =>
      inputs.length === 0
        ? "This artifact is behind the project as it stands now."
        : `Changed since this build: ${inputs.join(", ")}. The viewport is showing the superseded artifact.`,
    /**
     * The hold control's label is a VERB. It used to be `pinMode.pinned`
     * ("held"), so the bar printed a state word on a button beside two other
     * state words — four labels for one fact on an unbuilt part (§4.1's
     * 2026-09-01 amendment).
     */
    hold: "Hold",
    followCurrent: "Follow current",
    /** §4.5: the action states what it will discard before it does it. */
    followCurrentExplain:
      "Stop holding this artifact and show the current build instead. " +
      "The selection, crop, and measurement taken against the held artifact are discarded.",
    /**
     * The two axes the header must name (#78). The pin is canvas/export.
     * Rail selection is inspector/script. A held pin does not freeze the
     * inspector — that is locked — so this sentence must not claim it does.
     */
    pinSplit:
      "The pin is the canvas and export axis. The selected part is the inspector and script axis.",
    /**
     * Held-pin title. Names the source part when it is not the rail selection,
     * so hold-jig + select-kerf_card does not read as if kerf_card is on screen.
     */
    pinnedBanner: (heldFrom: string | null, selected: string | null): string => {
      if (heldFrom !== null && selected !== null && heldFrom !== selected) {
        return `Showing a held artifact from ${heldFrom}, not ${selected}. ${copy.header.pinSplit}`;
      }
      return `Showing a held artifact, not the current build. ${copy.header.pinSplit}`;
    },
    /**
     * The source part, beside the word `held` (§4.1, J-web-viewport-5).
     *
     * It used to live only on the chip's `title` and `data-pin-from`, so the
     * visible face read "digest · held · Follow current" while the stage was
     * showing one part and the inspector another. A tooltip is not a statement.
     */
    pinFrom: (part: string): string => `from ${part}`,
    /**
     * §4.1's inherited marking, in words (J-web-viewport-9).
     *
     * §4.1 says the header is visibly marked "and every panel below inherits
     * that marking", and nothing below the header ever did — the shell minted
     * `data-pin-mode` and the only three consumers were the chip's own CSS.
     * Each region now names WHAT IT IS SHOWING, and only while the two axes
     * disagree; a marker that is always on is not a marking.
     *
     * Two strings, not one, because the fact is not "something is unusual" but
     * "this region is showing THIS part and the other one is showing that one" —
     * which is precisely what one tint painted on both regions could not say.
     */
    pinSplitMarkerLabel: {
      stage: "Held",
      inspector: "Selected",
    },
    pinSplitMarker: {
      stage: (part: string): string => `This canvas and Export are showing ${part}'s held artifact.`,
      inspector: (part: string): string => `These panels are showing ${part}, the selected part.`,
    },
    /** The accessible form: both parts, because a region is met one at a time. */
    pinSplitMarkerFull: (heldPart: string, selectedPart: string): string =>
      `A held artifact from ${heldPart} is on the canvas while ${selectedPart} is selected. ${copy.header.pinSplit}`,
    unpinned: "Following the current build",
    /**
     * §4.7: "Disabled requires a `reason` prop… a disabled control in this app
     * must always be able to say why." There is nothing to hold until a build
     * has named an artifact, and the control says that rather than sitting inert.
     */
    holdUnavailable:
      "There is no artifact to hold: this part has no build whose artifact the workspace could pin.",
    /**
     * #90: the same sentence written for the other direction. Following current
     * with no current build would discard the held artifact for nothing.
     */
    followUnavailable: (part: string | null): string =>
      part === null
        ? "There is no current build to follow: no part is selected, so there is no artifact the workspace could pin."
        : `There is no current build to follow: ${part} has no artifact the workspace could pin.`,
    /** #83: the pin + Export + BOM cluster. */
    chromeGroup: "Artifact pin, export, and BOM",
  },

  /**
   * Header chrome next to the pin (issue #12). Export and BOM are simple
   * controls bound to the on-screen artifact, not only inspector tabs.
   */
  chrome: {
    export: "Export",
    exportTitle: "Export the pinned artifact",
    bom: "BOM",
    bomTitle: "Sourcing from this part's declared manufacturing fields",
    more: "Drawings, documents, and export history",
  },

  /**
   * BOM / sourcing inspector. Only manufacturing identity the part already
   * declares — process, stock, material spec. No vendor catalog.
   */
  sourcing: {
    heading: "Sourcing",
    subjectHeading: "This artifact",
    pin: "Pinned artifact",
    noPin: "No artifact is pinned.",
    boundTo: "Evaluated with artifact",
    unbound: "No current build; these values were parsed from the script text.",
    emptyTitle: "No sourcing fields declared",
    empty:
      "This part does not declare a process, stock form, blank size, or material spec, so there is nothing to source from.",
    undeclared: "not declared",
    undeclaredHeading: "Not declared",
    undeclaredNote:
      "Only manufacturing fields this part declares are used for sourcing. Nothing is looked up from a catalog.",
    catalogNote:
      "Sourcing is the process, stock, and material spec the part already declares. This workspace does not query a vendor catalog.",
    sourceHeading: "Read from",
    sourceLabel: "Source",
    source: {
      build_record:
        "the build record — the values as the worker evaluated them, so a computed field reads like a literal one",
      script_literals:
        "the script's string literals — this part has no current build to read runtime values from, so a computed field cannot be reported",
    },
    fields: {
      process: "process",
      stock_form: "stock form",
      blank_size: "blank size",
      material_spec: "material spec",
    },
  },

  /** §4.5 `pin_mode`, and the §4.1 build-state chip. */
  pinMode: {
    current: "current",
    pinned: "held",
  },
  /**
   * §4.1's COPY DEFECT, fixed. `pinMode.current` and `buildState.current` were
   * two different closed vocabularies that both spelled "current", rendered in
   * two chip styles ~600px apart on two different axes — pin freshness versus
   * build state. The build-state vocabulary now says "up to date"; the pin
   * vocabulary keeps "current". Two axes, two words.
   */
  buildState: {
    current: "up to date",
    preview: "preview",
    stale: "stale",
    failed: "failed",
    not_built: "not built",
  },

  rail: {
    title: "Project",
    /** §4.1(b): the rail overlay's toggle and its close control. */
    open: "Show the project rail",
    close: "Hide the project rail",
    partsHeading: "Parts",
    /**
     * Closed project-tree sections. Always listed, even when the engine has
     * projected no rows. The names are the inventory; emptiness is a fact.
     */
    sections: {
      analyses: "Analyses",
      docs: "Docs",
      globals: "Globals",
      imports: "Imports",
      materials: "Materials",
    },
    sectionEmptyTitle: "No facts",
    sectionEmpty: "The engine has not projected any items for this section.",
    /** §13.1: the rail shows the git axis; the header shows the artifact axis. */
    gitHeading: "Working tree",
    versionsHeading: "Versions",
    /**
     * §4.7's EmptyState: a heading and prose, not a lone grey sentence. Every
     * absence in this workspace is a composed state with a shape.
     */
    partsEmptyTitle: "No parts",
    partsEmpty: "This project declares no parts.",
    versionsEmptyTitle: "No history",
    versionsEmpty: "No commits touch this part yet.",
    versionsNoPartTitle: "No part selected",
    versionsNoPart: "Select a part to see its history.",
    /**
     * §4.7's second EmptyState rule: a shared cause is detected once. This
     * heading covers BOTH rail sections, which is why it names the pair rather
     * than the section it happens to be printed in.
     */
    gitAbsentTitle: "No working tree or history",
    cleanTree: "Working tree clean",
    dirtyCount: (n: number): string => (n === 1 ? "1 changed path" : `${n} changed paths`),
    dirtyMarkerLabel: "changed in the working tree",
    /** §13.1's Script-tab marker, as a word beside the icon (§3.13.2). */
    dirtyShort: "changed",
    dirtyOutsideParts: "Changed paths outside parts/",
    /**
     * A dirty path the server attributed to a part that is no longer a row in
     * `GET /parts` — typically deleted while `heph serve` was running (#95).
     */
    dirtyUnplaced: "Changed paths not on the part tree",
    /**
     * §13.1 reports a dirty tree and never hides one, but `.heph/` is the
     * workspace's OWN store — blobs, the state db, the serve token, agent logs —
     * and on the fixture it was 30-odd untracked rows drowning the part tree in
     * the 280px rail. One row, a count, and one click to the same facts.
     */
    generated: (n: number): string =>
      n === 1 ? "1 generated .heph path" : `${n} generated .heph paths`,
    generatedWhy:
      "Paths the workspace writes under .heph/ — the object store, the state database, and the agent's own files. They are reported because git reports them; none of them is part source.",
    /** §13.1's git identity: which repository this is, on the git axis. */
    branch: "Branch",
    head: "HEAD",
    /** §13.2: the read-only list of tags that exist on this repository. */
    tagsHeading: "Tags",
    /**
     * §13.2's other sense of "publish": creating an annotated git tag. Reserved
     * here so the wording lives in one file; the action itself is a keyed
     * mutation (`POST /git/tag`) and is not part of the read-only half.
     */
    tagRelease: "Tag release…",
    geometryCount: "geometries",
    notBuilt: "not built",
    buildFailed: "build failed",
    /**
     * §7A.11 (C7): the transient marker on a rail row whose build ref changed
     * across the last agent turn. It says *this changed*, never what it is now
     * — the value is behind the row, on the server projection the click
     * refetches. One word on the face; the sentence rides `title`.
     */
    turnChanged: "changed",
    turnChangedTitle: "This part's build changed during the last agent turn.",
  },

  /** §13.1: dirtiness is a `git status` fact, and it says which side is dirty. */
  gitStatus: {
    index: "staged",
    worktree: "unstaged",
    untracked: "untracked",
    both: "staged and unstaged",
  },

  stage: {
    tabsLabel: "Stage view",
    /**
     * The Views bar (2026-09-20). The horizontal tab strip over the stage is
     * struck; the same closed `STAGE_TABS` vocabulary is now a vertical bar in
     * the shell's leading column, so switching a view never costs a row of the
     * region it switches.
     */
    viewsLabel: "Views",
    viewsCollapse: "Collapse the views bar",
    viewsExpand: "Expand the views bar",
    tabs: {
      viewport: "Viewport",
      script: "Script",
      timeline: "Timeline",
      /* Inspector tab stays "Results" (§4.1, §6). This stage tab mounts the
         same ResultsPanel (heading: Geometry). Two visible tabs with the same
         word is the operator confusion #17's hide-when-stage-is-Results path
         does not cover: Viewport + inspector Results still showed both labels. */
      results: "Geometry",
      diff: "Diff",
    },
    diffPendingTitle: "Diff is not in this build",
    diffPending: "Per-part diff lands with the versions panel's compare action.",
    selectPartTitle: "No part selected",
    selectPart: "Select a part in the rail.",
  },

  /**
   * Statement Timeline. Marks come from `GET /parts/{part}/build` only —
   * projected `checkpoints[]`, last-good, failed, or the current artifact.
   */
  timeline: {
    heading: "Timeline",
    tabsLabel: "Build timeline",
    statement: "Statement",
    lastGood: "Last good",
    failed: "Failed",
    current: "Current",
    noPartTitle: "No part selected",
    noPart: "Select a part in the rail to rewind its last-good checkpoint.",
    notBuiltTitle: "Not built",
    notBuilt: "This part has no build, so there is no last-good checkpoint to rewind to.",
    okTitle: "Build succeeded",
    ok: "This build completed. The executor did not record a last-good checkpoint to rewind.",
    noCheckpointTitle: "No last-good checkpoint",
    noCheckpoint:
      "This failed build named no last-good artifact, so there is nothing to rewind to.",
    rewind: "Rewind to last good",
    followFailed: "Show the failed build",
    scrub: "Rewind the build",
  },

  /** §10: PARAMS sliders generated from `GET /parts/{part}/params`. */
  params: {
    heading: "PARAMS",
    emptyTitle: "No parameters",
    empty: "This part declares no PARAMS, so there are no sliders to show.",
    noPartTitle: "No part selected",
    noPart: "Select a part in the rail to edit its parameters.",
    loading: "Loading parameters…",
    conflict:
      "The parameter state changed before this edit landed. The sliders now show the live values; edit again to retry.",
    committing: "Applying parameter change…",
    reset: "Reset to default",
  },

  /** §5. The viewport, its overlays, and every named absence it can reach. */
  viewport: {
    retry: "Retry geometry",
    label: "Geometry",
    /**
     * §3.3's principle 5: every viewport state is a composed state with a
     * heading of its own. The sentences are unchanged; what they gained is a
     * title, an icon, and an ink that clears the legibility floor.
     */
    absenceTitle: {
      "no-pin": "No artifact pinned",
      loading: "Loading geometry",
      stale: "Showing the previous artifact",
      refused: "Geometry refused",
      "no-webgl": "No WebGL context",
      empty: "Nothing to draw",
    },
    loading: "Loading geometry…",
    noPin: "No artifact is pinned, so there is no geometry to show.",
    /**
     * §5.5: "During a rebuild the viewport keeps the **last completed**
     * artifact… It never blanks." This is the word for that state, and the
     * canvas underneath still holds the previous artifact's geometry.
     */
    stale:
      "Loading the newly pinned artifact. Until it arrives this is the last artifact that finished loading, not the one named in the header.",
    /** §5.1: the route never serves an unlinked GLB, so a refusal is an answer. */
    refused: "The server did not serve geometry for this artifact.",
    /**
     * WebGL is the one capability this client cannot substitute for. Saying so
     * beats a black rectangle: §4.4's rule is that a weak state says why it is
     * weak, and that rule is not only about provenance.
     */
    noWebgl:
      "This browser did not give the page a WebGL context, so the geometry cannot be drawn here. " +
      "Rendered images from the server are still available through the inspector.",
    empty: "This build has no solids to draw.",
    /** The same six sentences, keyed by the state the viewport reports. */
    absence: {
      "no-pin": "No artifact is pinned, so there is no geometry to show.",
      loading: "Loading geometry…",
      stale:
        "Loading the newly pinned artifact. Until it arrives this is the last artifact that finished loading, not the one named in the header.",
      refused: "The server did not serve geometry for this artifact.",
      "no-webgl":
        "This browser did not give the page a WebGL context, so the geometry cannot be drawn here. " +
        "Rendered images from the server are still available through the inspector.",
      empty: "This build has no solids to draw.",
    },
    /**
     * §5.5 (C10): the `not-built` absence names the part and both ways out.
     * The part name is a server projection (`GET /parts`,
     * `GET /parts/{part}/build`); the body is exactly the two remedies, each
     * in the reader's own vocabulary — the agent below, or the CLI.
     */
    notBuilt: {
      title: (part: string): string => `${part} has not been built`,
      ask: "Open the conversation to request a build.",
      open: "Open conversation",
      run: "Or run",
      command: (part: string): string => `heph build ${part}`,
    },
    /** §5.5: a screen-space readout, never a measurement, never a <Fact>. */
    readout: {
      view: "View",
      scale: "Scale",
      /** §3.11.5: the readout finally describes something visible. */
      grid: "Grid",
      /** The camera's half-height in model units per the axis label beside it. */
      units: "mm",
    },
    /**
     * §3.11.6's axis triad. The letters are the whole vocabulary: the triad
     * distinguishes its axes by letter rather than by hue, because §3.9 spends
     * hue on status and in that vocabulary red already means `fail`.
     */
    triad: {
      label: "Axis orientation",
      axis: { x: "X", y: "Y", z: "Z" },
    },
    /**
     * Operator appearance cluster (§3.11, §5.5). Words, not icons: the sprite
     * is closed at 18 ids and these controls are a scan, not a status.
     */
    appearance: {
      label: "Viewport appearance",
      wireframe: {
        label: "Wireframe",
        explain: "Hide the fill and keep the silhouette. Hidden solids still disappear with their outline.",
      },
      ortho: {
        label: "Ortho",
        explain:
          "Orthographic projection, matching the named views the renderer can reproduce. Off is a perspective viewing aid; Fit and the view cube stay the same camera.",
      },
      grid: {
        label: "Grid",
        explain: "Ground grid, spaced at the step the readout reports.",
      },
      triad: {
        label: "Axes",
        explain: "Axis triad in the same Z-up frame as the camera.",
      },
      material: {
        label: "Material",
        explain:
          "Override every solid with the viewport part colour, at least 4.5:1 against the ground. Off restores the exporter's own material; it does not invent a new one.",
      },
      /**
       * The extras that do not need to sit on a 580px stage at rest (#60).
       * Fit / iso / grid stay; wireframe, ortho, axes, material live here.
       */
      more: {
        label: "View",
        explain: "Wireframe, projection, axes, and the material override.",
        show: "Show view options",
        hide: "Hide view options",
      },
    },
    viewCube: {
      label: "View cube",
      namedLabel: "Named views",
      /**
       * The `+++` corner's ACCESSIBLE NAME, no longer a drawn glyph (B-7).
       *
       * The shipped cube painted this string inside a 16px corner plate, where
       * it clipped (client width 14, scroll width 18). The projected cube draws
       * words on faces only; every other target carries a name composed from
       * the six face words below, and this corner keeps its own because its
       * camera has a name of its own in `cameras.py`'s vocabulary.
       */
      iso: "iso",
      faces: {
        front: "Front",
        back: "Back",
        right: "Right",
        left: "Left",
        top: "Top",
        bottom: "Bottom",
      },
      /**
       * The CURRENT cell's `title` — §5.5's Fit, said where it now lives.
       *
       * Clicking the cell whose camera you are already on re-applies that
       * view's framing. Without a word for it the affordance reads as a no-op,
       * which is how Fit came to look removable in the first place. The
       * accessible NAME stays the camera's, because that is what the control
       * selects; this is the hover sentence.
       */
      refit: "Frame this view again",
      free: "Free orbit",
      /** §5.5: an orbited camera is still nameable, and the name is shown. */
      freeExplain:
        "Orbiting snapshots the nearest azimuth/elevation, so every camera this viewport reaches has a name the renderer can reproduce.",
    },
    explode: {
      label: "Explode",
      /** §1: the displacement is the server's; the client scales it and stops. */
      explain:
        "Each solid moves along the displacement the server published for it. The slider scales that displacement; nothing here computes a distance.",
      reset: "Collapse",
      /** §4.7: a disabled control always says why. */
      resetDisabled: "The assembly is already collapsed.",
      /** A 1-solid sheet cannot explode; the slider starts collapsed (#60). */
      noop: "This part is a single solid, so explode has nothing to separate.",
      disclose: "Show explode",
    },
    section: {
      label: "Section",
      enable: "Cut a section",
      disable: "Clear the section",
      /** §5.5 C18: the band yields the control, never the cut. */
      disclose: "Show section",
      yielded:
        "The stage is too narrow for the full section control. The cut itself is unchanged.",
      axis: "Axis",
      side: "Remove",
      offset: "Position",
      render: "Render section",
      renderDisabled: "A plate for this plane has already been asked for.",
      renderingTitle: "Rendering",
      rendering: "Rendering…",
      /** §5.3, said in the interface and not only in the spec. */
      previewLabel: "Live preview — not an evidentiary render",
      previewExplain:
        "The live cut is drawn by this browser while you drag. It is a working view: the rendered plate below is produced by the server's renderer, and that is the image any comparison uses.",
      plateLabel: "Server-rendered plate",
      plateFrom: "Rendered from",
      plateAbsent: "No plate has been rendered for this plane yet.",
      plateRefusedTitle: "No plate for this plane",
      plateRefused: "The server did not produce a section render for this plane.",
    },
  },

  script: {
    readOnly: "Read only",
    readOnlyWhy:
      "The script viewer is read only in this build. Editing is a store mutation, not a file write.",
    lines: "lines",
    loading: "Loading script…",
    /** The §2.6 pager, surfaced as a user-visible fact rather than a silent cut. */
    paged: (shown: number, total: number): string =>
      `Showing ${shown} of ${total} bytes of this snapshot.`,
    more: "Load the next page",
    complete: "Whole snapshot loaded.",
    oversizedLine:
      "One line of this snapshot is larger than a page on its own; the page ends inside it and the next page continues from the exact byte.",
    contentHash: "Content hash",
    snapshot: "Snapshot",
  },

  inspector: {
    /** §4.1(c): the drawer's height is explicit and the handle resizes it. */
    resize: "Resize the inspector",
    /** The fold control's labels. Both name the RESULT of the click. */
    collapse: "Collapse the inspector",
    expand: "Expand the inspector",
    tabsLabel: "Inspector",
    tabs: {
      results: "Results",
      properties: "Properties",
      provenance: "Provenance",
      checks: "Checks",
      dfm: "DFM",
      export: "Export",
      sourcing: "Sourcing",
    },
    pending: "This panel is not part of this build of the workspace yet.",
    noPartTitle: "No part selected",
    selectPart: "Select a part in the rail to inspect it.",
    /**
     * §4.7's disclosure over a `measured` value that is a structure
     * (`components/inspector/MeasuredValue.tsx`, J-web-stream-8). The clause
     * puts the raw object BEHIND a disclosure; this is the summary that opens
     * it, so the bytes stay reachable without being the reading surface.
     */
    measuredRaw: "As the engine recorded it",
    /**
     * A structure this build has no reader for. Said out loud rather than
     * stringified: §4.4 — a state that exists for a reason reads as designed,
     * and the same state with its content missing reads as a bug — and the
     * disclosure beside this sentence still carries every byte.
     */
    measuredUnreadable: "This measurement is a structure this page cannot summarize.",
  },

  /** §6.1 and §5.4: the build result's geometry list, and what may be hidden. */
  results: {
    heading: "Geometry",
    count: "geometries",
    /** §4.7's EmptyState: an absence is a composed state with a heading. */
    notBuiltTitle: "Not built",
    failedTitle: "Build failed",
    /** The group marker, as a word rather than as a sentence in a chip. */
    group: "group",
    notBuilt: "This part has no current build, so there is no build result to report.",
    failed: "The last build of this part failed, so the geometry list is empty.",
    metricsHeading: "Metrics",
    /** §5.4: a scene-graph property, never geometry. The words say so. */
    show: "Show in the viewport",
    hide: "Hide in the viewport",
    hidden: "hidden",
    /**
     * §6.1 (C16): the visibility toggles form a COLUMN whose header carries the
     * verb ONCE; no row prints it. Each row's compact toggle keeps a complete
     * accessible name — `Hide <solid label>` / `Show <solid label>` — because a
     * column of controls whose names are all "toggle" is a screen-reader row
     * lottery.
     */
    hideHeader: "Hide",
    hideSolid: (label: string): string => `Hide ${label}`,
    showSolid: (label: string): string => `Show ${label}`,
    /**
     * The count of this part's hidden entries, beside the toggles that produce
     * it. It used to live in the viewport's grid readout, which §5.5 defines as
     * "camera state and scale" — and where it also put chrome pixels into
     * G4.5's control region. See `GridReadout.tsx` for the measurement.
     */
    hiddenCount: (n: number): string => (n === 1 ? "1 hidden" : `${String(n)} hidden`),
    /**
     * ONE sentence, printed only while something is actually hidden.
     *
     * There were two, and they were always on screen: this one plus "Hiding
     * applies on the Viewport tab, to the geometry of the artifact currently
     * pinned." Two paragraphs about a toggle nobody had touched yet, under every
     * built part's geometry list. The fact is worth stating when it is load
     * bearing — a reader wondering whether hiding re-measured anything — and the
     * moment it becomes load bearing is the moment an entry is hidden.
     */
    hiddenNote:
      "Hiding removes the entry's meshes from the Viewport tab's scene graph. Every number here is unchanged.",
    groupNote:
      "This entry covers more than one solid; the toggle covers the group, which is the only namespace the build result gives.",
  },

  /** §6.2: "all metadata fields" resolved to the closed `part.*` vocabulary. */
  properties: {
    heading: "Manufacturing metadata",
    undeclared: "not declared",
    undeclaredNote:
      "Fields this part does not declare are listed so the absence is visible; the panel reports only what the script sets.",
    sourceHeading: "Read from",
    source: {
      build_record:
        "the build record — the values as the worker evaluated them, so a computed field reads like a literal one",
      script_literals:
        "the script's string literals — this part has no current build to read runtime values from, so a computed field cannot be reported",
    },
    boundTo: "Evaluated with artifact",
    unbound: "No current build; these values were parsed from the script text.",
    emptyTitle: "No metadata declared",
    empty: "This part declares none of the manufacturing metadata fields.",
    undeclaredHeading: "Not declared",
    sourceLabel: "Source",
  },

  /** §6.3: the client never runs checks; it renders the report's own verdicts. */
  checks: {
    heading: "Project checks",
    measured: "measured",
    bundle: "Check bundle",
    generation: "Generation",
    emptyTitle: "No checks",
    empty: "This project's check set declares no checks.",
    badge: {
      pass: "pass",
      fail: "fail",
      error: "error",
      /** §6.3: rendered as its own visible state, in words. */
      not_run: "not run",
    },
    badgeExplain: {
      pass: "The predicate ran and held.",
      fail: "The predicate ran and did not hold.",
      error:
        "The predicate could not be evaluated, so it has no verdict. This is not a pass and it is not a failure.",
      not_run: "This check was declared and the run did not reach it. Nothing about it is known.",
    },
    scope:
      "These are the project's checks, measured across every part with a current build. A part-scope check inside a script is reported with its build.",
  },

  /**
   * Recorded CAM projection (`GET /cam/status`), a subsection of the inspector
   * kept strictly separate from the ordinary CHECKS badges above. The route is
   * read-only historical sampled evidence and can NEVER report a current
   * verified clean result, so none of these five statuses is green and none of
   * this copy may read as manufacturing safety. No run/retry control exists
   * here: this endpoint has no supported initiation route in this slice.
   */
  cam: {
    heading: "CAM status (recorded)",
    scope: "Recorded sampled CAM evidence; not manufacturing certification.",
    historical:
      "This is historical recorded evidence. The web cannot verify the native toolchain on a read, so a clean-looking historical record is still not a current verified result.",
    staleNote:
      "Inputs changed after this evidence was recorded; the facts below are historical, not current.",
    notCheckedTitle: "Not checked",
    notChecked:
      "No CAM evaluation is recorded for this project. That is the absence of evidence, not a clean result.",
    status: {
      not_checked: "not checked",
      unknown: "unknown",
      stale: "stale",
      refused: "refused",
      partial: "partial",
    } as Readonly<Record<string, string>>,
    statusExplain: {
      not_checked:
        "No evaluation reached this setup. Nothing about it is known and this is not a pass.",
      unknown:
        "The recorded evidence cannot be verified by a web read, so its present state is unknown — even where historical measurements look clean.",
      stale: "A captured input changed after this evidence was recorded.",
      refused: "The recorded run declined to produce a result, for the reason shown.",
      partial: "The recorded evidence is incomplete; what is missing is named, not passed over.",
    } as Readonly<Record<string, string>>,
    reason: "Reason",
    measurementState: "Recorded measurement state",
    staleInputs: "Changed inputs",
    setup: "Setup",
    sourceArtifact: "Source artifact",
    programDigest: "Program digest (SHA-256)",
    nativeToolchain: "Recorded native toolchain hash (not verified live)",
    epoch: "Recorded input epoch",
    epochConfig: "Config",
    epochRegistries: "Registries",
    epochDeclarations: "Declaration digests",
    epochGenerations: "Generations",
    epochParts: "Part artifacts",
    declaration: "Captured setup declaration",
    declarationAssumed: "Declaration was assumed, not fully declared",
    stock: "Stock",
    fixture: "Fixture",
    fixtureMembers: "Fixture members",
    wcs: "Work coordinate system",
    spindleAxis: "Spindle axis",
    tolerances: "Declared budgets",
    operations: "Operations",
    operationColumns: "op · tool · moves · samples",
    coverage: "Coverage (sampled)",
    coverageCovered: "Covered feature/operation identities",
    coverageUncovered: "Uncovered",
    coverageOcclusions: "Occlusions",
    roundTrip: "Program round-trip",
    simulation: "Simulation (sampled)",
    budgets: "Declared simulation budgets",
    collision: "Collision (sampled, declared scene only)",
    collisionScene: "Declared scene",
    collisionChecked: "Checked bodies",
    collisionNotChecked: "Explicitly not checked",
    collisionEvents: "Collision events at samples",
    refusalReasons: "Recorded refusal reasons",
    findingReasons: "Recorded finding reasons",
    verdict: "verdict",
    provenance: "Provenance",
    unavailable: "unavailable",
    none: "none recorded",
  },

  /** §6.4: findings, descriptors, and the two DFM controls kept apart. */
  dfm: {
    heading: "Manufacturability findings",
    provenance: "Provenance",
    currentArtifact: "current artifact",
    otherArtifact: "other artifact / stale result",
    relationUnknown: "artifact relation unknown",
    incomplete: "Evaluation incomplete",
    summaryUnknown: "Evaluation summary unavailable",
    findingsReported: "Findings reported",
    findingsUnavailable: "Findings were reported, but their details are unavailable.",
    absentTitle: "Not evaluated",
    capabilityTitle: "No secure executor",
    cleanTitle: "No findings",
    descriptorPendingTitle: "Address only",
    absent:
      "No design-for-manufacture evaluation has been recorded for this part. That is not a clean result — it is the absence of one.",
    autoRun: "Automatic evaluation after each build",
    autoRunOn: "on",
    autoRunOff: "off",
    autoRunNote:
      "This is a project setting in the manifest, not a per-message flag, and it is read-only here.",
    process: "Process",
    pack: "Rule pack",
    registry: "Registry",
    material: "Material",
    resolvedFrom: "Measured against",
    resolved: {
      current: "the current artifact",
      artifact_ref: "a named artifact — a preview, not the current build",
      project_snapshot: "a project snapshot — not the current build",
    },
    severity: "Findings by severity",
    clean: "The rule pack ran and reported no findings.",
    errored: "Rules that could not be evaluated",
    erroredNote: "A rule that raised has no verdict. It is neither a finding nor a clean result.",
    truncated:
      "The finding list was cut short by the evaluation's own bound; what is shown is a prefix, not the whole.",
    measured: "measured",
    suggested: "suggested bound",
    tags: "tags",
    topology: "Topology",
    descriptorTitle: "Resolve this topology against the artifact it was measured on",
    descriptorPending:
      "Resolving a finding's topology is a server operation and the route that performs it is not served by this build. The descriptor below is the artifact-bound address the finding carries.",
    capabilityRefused:
      "This server has no secure executor, so design-for-manufacture rules cannot run at all. Nothing has been evaluated, and nothing about this part's manufacturability is known.",
  },

  /**
   * §22 — egress. The only Inspector tab containing a control that **writes**,
   * so its copy has two jobs the others do not: state the subject before the
   * controls, and name the retention every click creates.
   */
  export: {
    heading: "Take this geometry out",
    /** §22.7's TIGHTENING: the subject line, above any format button. */
    subjectHeading: "Exporting",
    pinned: "Artifact",
    pinMode: { current: "following the current build", pinned: "held" },
    part: "Part",
    subjectNote:
      "Every file below is made from this artifact, not from whatever the current build happens to be when you click.",

    subjectKinds: { export: "Model or cut file", drawing: "Drawing", doc: "Document" },
    /**
     * The option TEXT of every picker that names an engine value is that enum
     * value verbatim — `step`, `nested_sheet`, `bom` — and is not translated
     * here. (The one picker that is not an engine enum is the subject chooser,
     * whose values name which of §22.3's three routes a submission is for; its
     * labels are `subjectKinds` above.)
     * §22.1: "The engine's enum **is** the closed vocabulary and the client
     * renders it… never from a list of its own." A friendly-name map would be a
     * second vocabulary that has to be kept in step with the first, and the word
     * an operator picks would then differ from the word the export history, the
     * `paths` and the agent transcript all print. What follows is therefore only
     * the *labels of the controls*, never the values inside them.
     */
    format: "Format",
    layout: "Layout",
    layoutNote:
      "Layout applies to flat cut files only, so it is offered for DXF and SVG and nowhere else.",
    blank: "Blank",
    blankWidth: "Width (mm)",
    blankHeight: "Height (mm)",
    drawingKind: "Drawing",
    sheet: "Sheet",
    docKind: "Document",
    /** §22.7: two steps, not one — two routes with two failure modes. */
    run: "Export",
    running: "Exporting…",
    download: "Download",
    downloading: "Downloading…",
    twoSteps:
      "Export writes the file and records it. Download fetches the bytes. They are separate because they fail differently.",

    /** §22.1: the panel displays the resolved kerf; it never offers to set one. */
    kerfHeading: "Kerf",
    kerfApplied: "Applied",
    kerfSource: "Resolved from",
    kerfProcess: "Process",
    kerfSources: {
      dfm: "the process rule pack",
      explicit: "an explicit value",
      none: "nothing — this file is nominal",
    },
    kerfUncompensated:
      "No kerf was applied, so this cut file is nominal. The file is correct; a machine cutting it will remove material the path does not account for.",
    kerfNotBrowser:
      "Kerf comes from the process rule pack and is not set here. A per-click override would be recorded nowhere a second person would read it.",

    /** §22.6's retention, as designed copy rather than an omission. */
    historyHeading: "Exported from this part",
    historyEmpty: "Nothing has been exported from this part.",
    historyTotal: "Kept on disk",
    retention:
      "Exports are kept until they are unpinned from the command line. This workspace does not delete them.",
    retentionWhy:
      "Each exported file is kept, and so is the build it came from — which is what lets an old artifact be re-exported and its provenance still resolve.",
    source: "Made from",
    recordedPath: "Written to",

    /** §22.7's refusal table. Each is a designed state, not an error toast. */
    refusalHeading: "This cannot be exported",
    refusals: {
      invalid_source:
        "The held artifact is not a successful build's geometry, so there is nothing frozen to export.",
      addressing_error:
        "This part has no successful build to export. Build it, then hold the artifact you want.",
      blank_unknown:
        "Nesting needs a sheet size, and this part does not declare one that can be read without building it. Give a width and height below.",
      target_exists:
        "This exact file has already been exported from this artifact with these options, and files are never overwritten. Download the existing one below.",
      key_payload_mismatch:
        "This export was already run with different options. Change something, or download the file the first run produced.",
      export_too_large:
        "This file is too large for the browser to hold in memory. It is on disk in the project — fetch it from a terminal.",
      unknown_export:
        "The workspace has no committed record of this file, so it will not serve its bytes.",
      capability_not_available:
        "This server has no secure executor, so no geometry can be produced at all.",
      /**
       * §22.7's last table row, reachable since §19.40 wired the store's
       * admission guard into the build and export paths. It has to be named:
       * §22.6 calls "your builds stopped working because you downloaded too
       * much" the most confusing failure this section can produce, and the
       * generic `run_failed` below is exactly that failure with its cause
       * hidden. The remedy is a command, so the sentence is the command.
       */
      protected_quota_exceeded:
        "This project's kept files already exceed its storage quota, so nothing new can be produced until some of it is released. Run 'heph export list' to see what is held, and 'heph export unpin BLOB' to release one — it deletes nothing.",
      run_failed: "The export did not complete.",
    },
    /** §22.7: a stale part is not a refusal — the pin is exported and says so. */
    staleNote:
      "This part's script has moved on since this artifact was built. That is not a reason to refuse: the artifact is a real, complete build, and it is what will be exported.",
    noPin:
      "There is no held artifact to export. Select a part with a build, or hold an artifact in the header.",
    noPart: "Select a part to export from it.",
    tooLarge: "Too large to download here",
    downloadRefused: "The bytes could not be fetched",
  },

  /** §4.3's spine and §4.4's three shapes, each a designed state. */
  provenance: {
    heading: "Selection provenance",
    absentTitle: "Nothing selected",
    addressHeading: "Artifact-bound address",
    absent:
      "Nothing is selected. Provenance answers are produced by the server from a selection; the workspace never infers one.",
    unreachable:
      "Selection resolution is a server operation and its route is not served by this build, so a selection cannot be made here yet.",
    pinned: "Pinned artifact",
    kind: "Topology",
    tag: "Tag",
    source: "Resolved against",
    bundle: "Selection bundle",
    table: "Selection table",
    crop: "Crop",
    noCrop: "No crop artifact was minted for this selection.",
    selectionId: "Selection",
    solid: "Solid",
    topology: "Topology index",
    line: "Creating line",
    noLine: "This topology carries no tag, so there is no creating statement to name.",
    state: {
      tagged: "Tagged topology",
      owned: "Owned by a solid",
      unattributed: "No statement attribution",
    },
    /** §4.4: the italic sentences are the design point — a weak answer says why. */
    why: {
      tagged: "",
      owned:
        "This face was produced by a boolean, and Hephaestus does not attribute a boolean result face to an operand statement.",
      unattributed: "No statement attribution is available for this topology.",
    },
    /**
     * The closed reason vocabulary. §4.4: "the attribution existed and was not
     * retained" is a different fact from "the machinery cannot attribute this
     * face", and a panel that renders them identically claims the first while
     * the second is true.
     */
    reason: {
      source_map_not_stored:
        "This topology is tagged, but the pinned build's source map is no longer stored, so the creating statement cannot be recovered. This is a retention fact, not a limit of the attribution machinery.",
      boolean_result_face:
        "This face was produced by a boolean, and Hephaestus does not attribute a boolean result face to an operand statement.",
    },
    origin: {
      dfm_finding: "Reached from a manufacturability finding.",
      viewport: "Reached from a viewport selection.",
    },
  },

  stream: {
    connectionDetails: "Connection and history details",
    executionUnavailable: "Execution could not be confirmed. No message will be resent.",
    title: "Agent",
    collapse: "Hide the agent column",
    expand: "Show the agent column",
    resize: "Resize the agent column",
    width: (pixels: number) => `${String(pixels)} pixels`,
    switchSession: "Switch conversation",
    switchAction: "Switch",
    switchDone: "Done",

    /** §7.4's closed vocabulary on the Stream header, each with its reason. */
    state: {
      live: "live",
      reconnecting: "reconnecting",
      resyncing: "resyncing",
      historical: "historical",
      detached: "detached",
    },
    /**
     * AMENDED 2026-09-01 (§7.4(d)) — one sentence, ≤25 words, each.
     *
     * These are the badge's `title`, and a tooltip that runs to three lines is
     * read as an error dialog. `live` is retained although §7.4(a) never draws
     * the badge in that state: the map stays TOTAL over the closed vocabulary
     * so a sixth state cannot land without copy. Length is asserted in
     * `test/stream/metaCopy.test.ts`, both halves.
     */
    stateWhy: {
      live: "Attached to this session's event stream.",
      reconnecting: "The event stream closed and is being reopened.",
      resyncing:
        "The stream was dropped to protect the run and is reattaching; anything missed appears below as a labelled break.",
      historical: "Showing the recorded transcript, not a live stream.",
      detached: "Not attached to an event stream.",
    },

    /**
     * The runtime died under a request (`stream/runtimeFault.ts`).
     *
     * §7.4's five states are all claims about the socket, and the socket
     * survives a sidecar restart — so a well that showed only `live` after
     * `session.prompt` failed was stating the one true thing that did not
     * matter. These three sentences say which grade of "the runtime is not
     * answering" the server actually gave us, and none of them claims more.
     */
    runtimeFault: {
      process_down: "runtime restarted",
      timeout: "runtime not answering",
      unreachable: "runtime unreachable",
    },
    runtimeFaultTitle: "The agent runtime stopped answering",
    /**
     * AMENDED 2026-09-01 (§7.4(d)) — the grade, in one sentence.
     *
     * These three ran 29-43 words each and stated the mechanism twice: once
     * here, and once in the run-end band the transcript already draws. **The
     * cause is never shortened away** — `runtimeFault`'s three-word verdicts
     * are untouched — and the paragraph is not deleted either: it moves to
     * `runtimeFaultDetail` below, which the fault band hangs on `title`.
     */
    runtimeFaultWhy: {
      process_down: "The agent runtime restarted or exited while this page was talking to it.",
      timeout: "The agent runtime did not answer in time.",
      unreachable: "The server failed this session request without naming a reason.",
    },
    /**
     * The long form, on `title` (§7.4(d): "what is cut is the paragraph
     * explaining the mechanism, which belongs on `title`"). Total over the same
     * three grades, for the same reason `stateWhy` is total over five states.
     */
    runtimeFaultDetail: {
      process_down:
        "Anything the runtime was running at the time is gone — a restart ends every turn in flight — and a run that ended this way records no run-end band below.",
      timeout:
        "A turn that was running may have been lost, and a run that ended this way records no run-end band below.",
      unreachable:
        "The agent runtime is the only process behind these routes, so it is the likely cause — but the server did not say so, and this page does not claim it did.",
    },
    /** The turn is not retried here; §7A.5 forbids it. Recovery is New session. */
    runtimeFaultNext: "This session cannot take another prompt; start a new session.",
    /** §7A.5's reason, on `title`: why nothing is resent for you. */
    runtimeFaultNextDetail:
      "Nothing is resent on its own, because a turn that may have started must not be started twice.",

    /** §2.4's `agent_unavailable`, said in words rather than as an empty panel. */
    noAgentTitle: "No runtime attached",
    noAgent:
      "This server has no agent runtime attached, so it has no sessions to show. Start it with a provider configuration to create or attach one.",
    noSessionsTitle: "No sessions",
    noSessions: "No sessions are attached to this server.",
    /**
     * §7.4(e), added 2026-09-05: this session exists and has no transcript.
     *
     * Distinct from `noSessionsTitle` on purpose — that one says the SERVER has
     * no sessions, which is a different and, with a session selected, false
     * claim. The read succeeded and there is nothing in it; that is a fact, so
     * it is said. No action string: §7.1 puts the create in the strip and the
     * composer directly below this state is what starts the first turn
     * (`stream/streamChrome.ts::showsEmptyTranscript`).
     */
    emptyTranscriptTitle: "No turns yet",
    emptyTranscript: "This session has not been prompted. What you send goes here.",
    /**
     * §7.1(a), amended 2026-09-01: retained as the tab list's `aria-label` and
     * drawn nowhere. The `<h2>` it used to fill is struck — a heading over a
     * list whose accessible name is the same word said "session" twice above a
     * strip of sessions.
     */
    sessionsHeading: "Sessions",
    /*
     * `selectSessionTitle` and `selectSession` are REMOVED (§7A.10(e)(2),
     * amended 2026-09-01). Neither had an importer under `web/src`: the panel
     * with no session selected renders §7A.2's create invitation, not a
     * "select a session" instruction, and a copy key nothing draws is the dead
     * surface §0.2b's repair (c) is about.
     */
    /**
     * §7.1(b): the `+` at the end of the strip, when a part is selected and the
     * control therefore has two entries. Icon-only controls carry their label
     * as `aria-label` (§3.12), so this is the name the control is announced by.
     */
    createMenu: "New conversation",

    /** §7.1's tab list; the profile and edge words are the server's own. */
    profile: {
      orchestrator: "orchestrator",
      part: "part",
      quick_edit: "quick edit",
    },
    edgeKind: {
      quick_edit: "quick edit of",
      delegation: "delegated by",
    },
    /**
     * AMENDED 2026-09-02 (§7.1 C6) — a tab is named for what it is, never for
     * the button that makes one. These are the session-kind nouns for the
     * no-remembered-prompt fallback title (`tread · quick edit`): noun phrases
     * from server facts, distinct by construction from every create-control
     * label (`createOrchestrator`, `createPart`, `createMenu`).
     */
    tabKind: {
      quick_edit: "quick edit",
      delegation: "delegated",
    },
    /**
     * §2.8's thread state. The unlinked word is not a visible subtitle.
     *
     * "threaded" beside a tab that is visibly indented under its parent
     * restates the indent, and at ~380px it was the third metadata string on a
     * one-session tab row — the "wall of badges" an operator read as chrome
     * rather than as content. §2.8's requirement is specifically about the
     * other case ("a pre-existing transcript reopens flat and says why"), so
     * the unlinked word is not printed on a root (a root is not a missing
     * parent). `unlinkedWhy` stays on `title`. Both states remain
     * addressable through `data-thread-state`, unchanged.
     */
    threadState: {
      linked: "threaded",
      unlinked: "project session",
    },
    /**
     * A root is not a missing parent. The tab subtitle uses this instead of
     * `threadState.unlinked` ("no parent" was the lie #62/#66 named).
     */
    projectSession: "project session",
    unlinkedWhy:
      "No parent edge is recorded for this session. It is either a root, or a transcript older than the threading table — in which case its parent cannot be recovered and is not guessed at.",
    threadBounded:
      "The walk up this thread hit its depth bound before reaching a root, so the tabs above may not be the whole tree.",

    /** §8: history is the prefix, the live stream is the suffix, the join is seen. */
    deliveryDetails: "Delivery details",
    turnDetails: "Turn details",
    runDetails: "Execution details",
    seam: "Earlier messages came from history and subsequent messages arrived on this page; their event identities remain separate.",
    /**
     * §7.4, amended 2026-09-03: the seam over a run this tab did NOT hold from
     * its start.
     *
     * `seam` claims the transcript ENDS here. On a mid-run attach that claim is
     * false — output of the run below exists that this tab never received — and
     * a reader who believes it reads a truncated run as a whole one. The tab
     * decides which of the two it is from held frames alone (`transcript.ts`'s
     * `seamKind`: a live run's `seq` starts at 0, so a first frame with
     * `seq > 0` proves frames went by unseen).
     */
    seamMidRun:
      "Some earlier output is not shown; this page connected after the turn began.",
    historyLoading: "Loading recorded conversation…",
    historyPages: (pages: number): string =>
      pages === 1 ? "1 page of recorded transcript" : `${pages} pages of recorded transcript`,
    historyTruncated:
      "Stopped after the page limit for one reopen; this transcript is longer than what is shown.",
    historyFailed: "The recorded transcript could not be read.",
    historyRetry: "Retry history read",
    /*
     * `historyFailedShort` is REMOVED (§7A.10(e)(2), amended 2026-09-01). It
     * was a duplicate of `historyFailed` byte for byte and its only reader was
     * an assertion that the panel did not render it — "a copy key that only a
     * test reads is a string the product does not have". `StreamHeader` draws
     * `historyFailed`, and the test now asserts against that.
     */
    jumpToLatest: "Latest",
    jumpToLatestWhy:
      "Show the newest turn. Following stopped when this transcript was scrolled up.",

    /**
     * §8's named absences — kept as unused house copy so the keys stay in
     * `copy.ts`. AMENDED 2026-09-03: neither sentence renders in the well.
     * Operator prompts restore from history's `user_prompts`; a finished turn
     * looks finished. The terminal hedge belongs in application logs, not here.
     */
    absence: {
      user_prompt: "Prompts aren't recorded, so this transcript shows only the agent's side.",
      terminal: "This reopened transcript doesn't show how the run ended.",
    },
    absenceDetail: {
      user_prompt:
        "The recorded event vocabulary has no user_prompt kind, so what was typed into the composer is not recoverable from a reopened transcript and is not reconstructed here.",
      terminal:
        "Run outcomes are recorded live and are not part of a reopened transcript, so no run-end band is shown here. Nothing below implies a run is still open.",
    },

    /**
     * §7.3's presentation rows (amended 2026-09-02, C1/C2/C21): the two
     * client-minted rows state their own nature on their visible face — a
     * marker word in `.code` muted plus an accessible not-a-recorded-event
     * equivalent — and `title` carries only the long form, because a
     * disclosure only a hovering mouse can read is not a disclosure.
     */
    localEcho: {
      /** The visible-at-rest marker word, C2's contract verbatim. */
      marker: "You",
      unknown: "Delivery unconfirmed",
      accessible: "Message sent from this page.",
      title: "Message sent from this page; history may later confirm it.",
      /**
       * §7A.5, amended 2026-09-03: the SECOND marker word, for an echo whose
       * POST the server refused by name.
       *
       * It sits beside `marker` rather than replacing it — the row is still an
       * unrecorded local echo, and it is now also a turn that never started.
       * `refused` and `unknown` stay two words for two different facts: an
       * `unknown` POST MAY have started a turn (the stream is the authority), a
       * refused one definitively did not and the text is still sendable. The
       * server's own reason word renders beside this one, VERBATIM and never
       * translated — a reason this build has never heard of still renders,
       * correctly, as itself.
       */
      refused: {
        /** The visible-at-rest marker word, in `.code` muted beside `marker`. */
        marker: "refused",
        accessible: "Message not sent. This attempt did not start a turn.",
        title:
          "The server refused this prompt by name, so the turn did not start and nothing ran. The words above were typed on this page, are kept verbatim, and are still sendable; the word beside this one is the server's own reason, rendered as it was received.",
      },
    },
    userPrompt: {
      /**
       * §7.3(a), added 2026-09-03 — the restored operator row's VISIBLE role
       * marker: a short house word in `.code` at `--ink-muted`, paired with
       * `accessible` below. Names the SPEAKER, not the medium: the agent's own
       * rows carry no marker, because the model is this surface's default
       * voice. Not a possessive, not a name, not "you".
       */
      marker: "You",
      accessible: "Your message.",
      /**
       * §2.8(3), amended 2026-09-03 — the ONE user-role turn the sidecar writes
       * itself: the continuation sentence of a transient retry. Same row shape,
       * a different speaker, named so a machine's sentence is never shown as
       * the operator's.
       */
      markerAgent: "Agent continuation",
      accessibleAgent:
        "Continuation prompt the agent runtime sent itself after a transient provider fault, not the operator's words.",
      /**
       * §7.3(b′): the restored row whose `text` is null. One sentence, in the
       * §7.4(d) shape, saying what the record lacks rather than the bare word
       * "unavailable".
       */
      unrecoverable:
        "The operator's own sentence was not recorded separately for this turn, so it is not shown here.",
      /**
       * §7.3(b), added 2026-09-03 — the closed-by-default `[data-prompt-envelope]`
       * disclosure inside a `user-prompt` row, when `envelope` is non-null.
       *
       * `label` must itself say this is the SERVER's projection, not the
       * operator's own words — the disclosure sits inside the operator's row,
       * where a bare "context" reads as something they wrote. `title` carries
       * the mechanism (never markdown, opens with a `#` heading) for a reader
       * who wants it.
       */
      envelope: {
        label: "Attached workspace context",
        accessible:
          "Workspace context this server composed and sent with this turn, not the operator's own words.",
        title:
          "This block is the workspace-context projection the server composed and sent alongside the operator's message. It is shown here exactly as it was sent, as preformatted text rather than through this transcript's markdown renderer, and it is not something the operator wrote.",
      },
    },
    /**
     * §7.3(c), added 2026-09-03 — the `[data-row="turn-outcome"]` label under a
     * turn that did not simply finish. One sentence each, the state as a word;
     * absence of `outcome` on a turn means it completed, so no fourth key named
     * "completed" belongs here. The server's own `message`, when recorded,
     * renders VERBATIM BESIDE this sentence and never replaces it — the house
     * sentence is what guarantees the row says something even when the
     * recorded message is empty, absent, or unhelpful.
     */
    turnOutcome: {
      completed: "This earlier turn finished.",
      cancelled: "This earlier turn was cancelled.",
      error: "This earlier turn ended with an error.",
      interrupted: "This earlier turn was interrupted.",
    },
    runStart: {
      label: "run",
      accessible: "Turn boundary drawn by this page; not a recorded event.",
      title:
        "A new run began here. This boundary is derived by this page from the live frames it already holds; it is not a recorded event and is never reconstructed from a reopened transcript.",
    },

    /** §7.4 / §2.7: a resync is labelled, and never healed from history. */
    /**
     * AMENDED 2026-09-01 (§7.4(d)) — one sentence per outcome.
     *
     * The verdict survives whole: `gap` still says the events **are not
     * recovered**, which is the one thing §2.7 forbids this break from
     * softening. What moved to `title` is the mechanism — the two identity
     * namespaces of §2.8 — which explains *why* they cannot be recovered and is
     * not the fact the reader needs mid-transcript.
     */
    resync: {
      title: "Connection gap",
      pending: "Reconnecting — some output may be missing.",
      contiguous: "Connection restored — no output was missed at this break.",
      gap: "Some output is missing here — not recovered.",
      unknown: "Connection restored — whether output was missed is still unknown.",
      after: "Last event before the break",
    },
    /** The long form of each outcome, on the break's `title` (§7.4(d)). */
    resyncDetail: {
      pending:
        "The page is reattaching to the run's event stream. Until the first event arrives there is nothing to compare against, so whether the gap contains events is not yet decidable.",
      contiguous:
        "The first event after the break carries the sequence number that follows the last one this page saw, so the live buffer lost nothing between them.",
      gap: "The events in between are gone from the live buffer and are not healed from the recorded transcript: live events are keyed (run_id, seq) and historical ones (session_id, ordinal), and the two do not share an identity.",
      unknown:
        "The stream was dropped and reattached, and nothing has arrived for that run since, so there is no later event to compare against and no claim is made.",
    },

    /** §7.2's chip. `unknown` is the section's own named fallback. */
    chip: {
      status: {
        running: "No result",
        ok: "Done",
        error: "Failed",
        unknown: "Unknown",
      },
      unnamed: "Tool call",
      failed: "Tool failed. Open the call for its result.",
      unknownWhy: "This transcript does not record whether the call failed.",
      runningWhy: "No result for this call is recorded here.",
      callMissing: "The call this result belongs to is not on this page.",
      arguments: "Arguments",
      fields: "Result",
      /**
       * The chip's collapsed detail (`stream/toolSummary.ts`).
       *
       * A successful call's headline is above this control; what is behind it
       * is the call's arguments and every field of the result document, which
       * is the wire format and reads like one. §7.2's `data-field` nodes are
       * all still in the DOM — collapsed, never dropped — because the gate
       * reads the attribute set and a reader reads the sentence.
       */
      detailLabel: "Detail",
      /**
       * §7.2 (b), amended 2026-09-01: this count is the disclosure's first
       * line, never the resting chip face. On the face it was chrome about a
       * list; behind the control it tells a reader who asked for the list how
       * long it is. `data-field` nodes are unchanged in both states.
       */
      detail: (fields: number): string =>
        fields === 1 ? "1 result field" : `${String(fields)} result fields`,
      /** §7.2's own count, when nothing in the document was short enough to headline. */
      summaryOpaque: "This result carries identifiers only; open the detail to read them.",
      unparsed: {
        empty: "This call recorded no result document.",
        not_json: "This result is not a JSON document, so its fields cannot be named.",
        not_an_object: "This result is not a JSON object, so it has no fields to name.",
      },
      unparsedNote:
        "No result fields are shown, and none are invented. The raw result is below as it was recorded.",
      raw: "Recorded result",
      reference: "reference",
    },

    /** §7.3's kinds. */
    thought: "Reasoning",
    thoughtParts: (n: number): string => (n === 1 ? "1 part" : `${n} parts`),
    /**
     * W4: a named absence for a `thought` run whose joined text is empty.
     *
     * W1 guards this at the source — an empty `thinking` delta never reaches
     * the wire (agent/src/session/history.ts) — so this is the client's own
     * defensive floor for whatever gets through anyway: an empty `Reasoning`
     * disclosure that opens on nothing reads as a broken control, not as "no
     * reasoning happened here". This sentence renders in its place instead.
     */
    thoughtEmpty: "This model produced no reasoning text for this step.",
    audit: "Audit",
    unknownKind: "This event is outside the published event vocabulary and is shown unread.",
    image: {
      alt: "Image produced by the agent",
      identityUnavailable: "Image identity unavailable (legacy or missing metadata).",
      requestedPart: "Requested part",
      source: "Source",
      render: "Render",
      /** §7.3: history keeps metadata, never image bytes. */
      historicalPlaceholder:
        "An image was produced here. A reopened transcript keeps metadata only — the bytes are not retained — so the image itself cannot be shown.",
      undecodable:
        "This image could not be decoded and is described rather than shown, so the transcript does not read as though no image was produced.",
      mimeType: "Type",
      bytes: "Bytes",
    },
    terminal: {
      title: "Turn outcome",
      state: "Outcome",
      unknown: "This turn’s outcome is unknown.",
      outcomes: {
        completed: "This turn finished.",
        cancelled: "This turn was cancelled.",
        failed: "This turn failed.",
        interrupted: "This turn was interrupted.",
        timed_out: "This turn timed out.",
      },
      /**
       * §7.3, amended 2026-09-05: the terminal id's LABEL, spent on the band's
       * `title` and nowhere else.
       *
       * It used to be drawn as a third visible line — `Terminal: terminal:run-…`
       * — an internal identity at the weight of the outcome, labelled with a
       * noun that reads as a shell terminal (J-web-stream-9). §7.1's
       * 2026-09-03 rule puts a machine identity on the `title` and the data
       * attribute; the band already carried `data-terminal-id`, so the visible
       * line was the third copy of a value nobody reads by eye. Renamed from
       * `id` so a re-add has to be deliberate.
       */
      identity: "Terminal id",
      /** §7.3: "the model stopped" and "the plumbing gave up" are different facts. */
      backpressure:
        "This run was stopped because a client attached to it could not keep up with its events, not because the model or a tool failed.",
    },

    /** §7.3 / §7A.7's AskUserWidget — the one place this workspace answers. */
    ask: {
      title: "Question for you",
      recovered: "Recovered from the live run. This is current question state, not a recorded event.",
      recoveryChecking: "Checking the live question. Held content is retained; no answer or message will be sent automatically.",
      question: "Question",
      options: "Options",
      noOptions: "This question recorded no options.",
      consequenceMissing: "No consequence was recorded for this option.",
      answer: "Answer recorded:",
      answerInDetails: "See the recorded selection in Details.",
      details: "Details",
      goToQuestion: "Go to question",
      pending: "Waiting for your answer",
      /** §7.3: a reopened widget is rebuilt from the call and result, not the events. */
      fromToolResult:
        "Rebuilt from the recorded ask_user call and its result. The live question and answer events are not part of a reopened transcript.",

      /** §7A.7's affordance, named for the operator rather than implied. */
      freeTextLabel: "Or answer in your own words",
      freeTextPlaceholder: "Your answer",
      submit: "Send answer",
      submitMulti: "Send selected answers",
      sending: "Recording answer",
      checking: "Checking whether the answer was recorded. Nothing will be sent again.",
      multiHint: "Choose every option that applies, then send.",
      /**
       * §4.7's disabled-reason rule, for the three states that turn a control
       * off without the widget already printing a sentence about it.
       */
      chooseFirst: "Choose at least one option before sending.",
      typeFirst: "Type an answer before sending.",
      answeredAlready: "This question has already been answered.",
      /**
       * §7A.7: `404 unknown_question` is a first-class rendered state, in place
       * and not in a toast. The route cannot tell the three apart, so neither
       * does this sentence — claiming "someone answered first" would state a
       * fact the server did not give us.
       */
      abandoned:
        "This question is no longer open. No answer is available in the held evidence.",
      /**
       * `data-runtime-fault` is set and this run never produced a `terminal`.
       * Same `abandoned` state — no sixth §7.4 / §7A.7 value — said in words
       * that name the restart and the recovery.
       */
      abandonedRuntime:
        "The agent runtime stopped answering before this question could be answered. Start a new session — this one cannot take the answer.",
      /**
       * An answer accepted before death stays recorded. The run did not
       * resume; do not relabel this "already answered".
       */
      answeredRunLost:
        "This answer was recorded. The run did not resume after the runtime stopped answering.",
      /** A named refusal from §2.4's envelope, rendered as itself (§4.4). */
      failed: "The server refused this answer:",
      /**
       * The four reasons a widget cannot be answered from this page, each said
       * out loud: a disabled control with no explanation is indistinguishable
       * from a broken one.
       */
      unavailable: {
        reopened:
          "The recorded call has no live question address. An answer cannot be submitted from this record; this does not establish that the run ended.",
        no_question_id:
          "This question carries no question id, so no client can address an answer to it. It was raised by a sidecar older than the id.",
        no_session:
          "This event carries no session id — the run's session binding has been evicted — so an answer cannot be routed to the run that asked.",
        no_answer_shape:
          "This question offers no options and does not allow free text, so it admits no answer this page could give.",
      },
    },
  },

  /** Named absences. A missing answer says which kind of missing it is. */
  absent: {
    unavailable: "unavailable",
    noGit: "This project is not inside a git work tree, so there is no history to show.",
    gitUnavailable: "git is not available to the server, so the working tree cannot be read.",
    loading: "Loading…",
  },

  /**
   * §7A — the composer. The surface that **speaks**.
   *
   * §7A.8's argument for why a disabled composer is right and its silence was
   * wrong governs half of these strings: "a state that exists for a reason
   * reads as designed; the same state with its content missing reads as a bug"
   * (§4.4). Every disabled state below therefore has a reason, and every reason
   * says what to do next.
   */
  composer: {
    label: "Message the agent",
    placeholder: "Ask the agent about this, or tell it what to change.",
    send: "Send",
    sending: "Sending request",
    submittedAttempt: "Submitted attempt (not queued)",
    nextDraft: "Draft for next message",
    nextDraftHint: "Not sent or queued.",
    receiptUncertain: "Execution evidence is available but the request receipt is missing; nothing will be resent.",
    recoveryNext: "Review the result before writing a new request.",
    /**
     * "Cancel the run" wrapped the actions row at 420px, pushing §7A.3's
     * disclosure onto a second line under an idle composer. The word is the
     * control; every reason string below still says which run and why.
     */
    cancel: "Stop",
    checking: "Checking execution before sending.",
    stopRequested: "Stop requested; waiting for confirmation.",
    retryStop: "Retry Stop",
    stopAcknowledged: "Stop acknowledged; waiting for the run to finish cleanup.",
    stopUncertain: "Stop delivery uncertain — request or response may be lost; checking execution, with no automatic retry.",
    deliveryUncertain: "Delivery uncertain — checking execution; nothing will be resent.",
    deliveryDetails: "Delivery details",
    keepDraft: "Keep draft for a new send",
    notSent: (reason: string): string => `Not sent (${reason}). Draft kept.`,
    /**
     * The keyboard, which is how a conversation is actually held.
     *
     * A textarea with a Send button and no key binding is a form, not a chat:
     * every turn costs a trip to the pointer. Enter sends and Shift+Enter opens
     * a line, which is the binding every reader already has in their fingers —
     * and it is announced, because an unannounced one is indistinguishable from
     * a text box that loses your newline.
     */
    sendHint: "Enter sends · Shift+Enter for a new line",
    /**
     * Mid-turn the box stays typable (#63) so the next message can be written,
     * but Enter must not look bound. A silent `submit()` return is the same
     * class of lie as a Send that looks enabled and does nothing (#44).
     */
    sendHintBusy: "Draft only · not sent or queued · Shift+Enter for a new line",

    /**
     * §7A.5's TIGHTENING: the composer never retries a prompt automatically.
     * "An auto-retry over an at-least-once route is a duplicate-turn generator
     * with a spinner on it." So the failure state hands the operator their own
     * words back and tells them where the truth is.
     */
    sendUnknownTitle: "This turn may have started",
    sendUnknown:
      "The request to start this turn did not come back. It may have started anyway, so it is not sent again automatically — your text is still here, and the transcript above is the authority for what actually ran.",
    retry: "Send again",

    /** §7A.5's named limit: cancel is unavailable until a run id arrives. */
    cancelNoRun:
      "This turn has not reported a run id yet. Cancelling needs one, and it arrives with the first event of the run.",
    cancelNoStream:
      "This page is not attached to the event stream, so it has no way to learn this run's id. Cancelling needs one.",
    cancelIdle: "There is no turn running to cancel.",
    cancelled: (questions: number): string =>
      questions === 0
        ? "Cancelled."
        : questions === 1
          ? "Cancelled. One pending question was released."
          : `Cancelled. ${questions} pending questions were released.`,

    /**
     * §7A.10's closed `data-disabled-reason` vocabulary, one sentence each.
     * `agent_unavailable` is the long one on purpose (§7A.8): it is the state
     * that produced a product review finding, and silence is what produced it.
     */
    disabled: {
      agent_unavailable:
        "This server has no agent runtime attached, so there is nobody to send this to.",
      run_in_flight:
        "A task is active. This draft is not sent or queued. Wait for it to finish, or use Stop.",
      no_session: "No session is selected; Send will create a session.",
      history_unavailable: "Recorded history is unavailable. Retry the read before sending; draft kept.",
      runtime_unavailable: "Runtime unavailable. Draft kept; sending is blocked.",
      unknown_session: "This session is unknown to the server. Draft kept; select another session.",
      images_unsupported: "Images are held locally, not sent. Remove them before sending.",
    },
    /**
     * `run_in_flight` disables SEND, never the text box.
     *
     * The shipped composer disabled the textarea on every reason alike, so a
     * `run_in_flight` refusal left a box that could not be typed into and a
     * button that could not be pressed, with nothing in the UI able to clear
     * either — the operator's only exit was another tab. Composing while a turn
     * finishes is exactly what the wait is for, so the box stays live and the
     * refusal clears itself when the run reports its terminal.
     */
    runInFlightCompose: "You can write the next message while this turn finishes.",
    runInFlightHolder: (title: string): string => `Not sent — ${title} is busy. Draft kept.`,

    /** §7A.3's chip row: the references this turn will carry, each droppable. */
    contextHeading: "This message will carry",
    /**
     * §7A.3(a)'s resting line. The label is the whole sentence: the members
     * that follow are the closed §4.5 tokens and echoed identifiers the
     * envelope carries, and a longer preamble would be words about words.
     */
    contextSummary: "Next message includes:",
    scopeMismatch: (scope: string, viewed: string, included: boolean): string =>
      `Conversation scoped to ${scope}; ${included ? `next message includes the viewed ${viewed}` : `viewing ${viewed} (part reference excluded)`}.`,
    viewScope: (part: string): string => `View ${part}`,
    /** The blank canvas, in one word. The long form is `contextNone`. */
    contextEmpty: "none",
    /** §7A.3(a)'s `+N`: a count of the client's own envelope members. */
    contextMore: (n: number): string => `+${n}`,
    /**
     * §7A.3(e): an excluded member stays VISIBLE. "The agent will not be told
     * about the selection" is a fact about what is being sent, and the quiet
     * path is only for the envelope the workspace state implies.
     */
    contextExcluded: (label: string): string => `−${label}`,
    contextDrop: (label: string): string => `Do not send ${label}`,
    contextNone:
      "This message carries no workspace references, so the agent is told nothing about this page.",
    contextKey: {
      part: "part",
      artifact_ref: "artifact",
      pin_mode: "pin",
      stage_tab: "stage tab",
      inspector_tab: "inspector tab",
      view: "view",
      explode_t: "explode",
      section_plane: "section",
      hidden_labels: "hidden",
      selection: "selection",
      focus: "focus",
    },
    hiddenCount: (n: number): string => (n === 1 ? "1 label hidden" : `${n} labels hidden`),
    /**
     * §7A.3's disclosure: what the agent will actually be told.
     *
     * AMENDED 2026-09-01 (§7A.10(c)) — one word each. The control is no longer a
     * full `secondary` button in the action row; it is a compact quiet toggle
     * attached to the summary line, and the line beside it already says what is
     * being previewed. "Composer preview" on a control that sits inside the
     * composer, under a line that starts `Context:`, spent three words saying
     * where it was.
     */
    disclose: "Preview",
    discloseHide: "Hide",
    discloseAdvisory:
      "A preview: the message is composed again when it is sent, so the agent receives the version echoed back on the turn.",
    discloseTruncated:
      "This is longer than one context block may be, so it was cut and the agent is told so.",
    discloseEmpty: "Nothing — the agent is told only what you type.",
    discloseFailed: "The preview could not be composed.",

    /**
     * Session chrome (issue #13 / #114). Model identifiers still come from
     * `GET /providers` — never a house name — but the idle composer does not
     * draw them. Effort is not a prompt field and is not projected.
     * `model` / `noModels` left with the chip. DFM copy below labels the two
     * §6.4 inspector actions; the composer does not host them.
     */
    // Turn controls are backed by the prompt contract. They describe model
    // effort and interaction context; they never masquerade as DFM execution.
    addCurrentView: "Add current view",
    removeCurrentView: "Remove current view",
    addCurrentViewWhy:
      "Include this page's view and selection in the context the agent is told.",
    plan: "Plan",
    /** The image attachment control and what it says when it holds files. */
    attachImage: "Attach an image",
    attachImageWhy:
      "Send a photo, a screenshot or a sketch with this message, by picking a file or pasting one into the box.",
    imagesHeld: "Images are held only in this conversation. Remove them before sending; they are not uploaded.",
    attachedImages: (count: number): string =>
      count === 1 ? "1 image attached" : `${String(count)} images attached`,
    removeImage: (name: string): string => `Remove ${name}`,
    /** The two chat modes, on one control. `modeling` is the server's word. */
    modeBuild: "Build",
    modeSwitchToPlan: "Switch to Plan: the agent proposes and does not write.",
    modeSwitchToBuild: "Switch to Build: the agent may change the model.",
    planWhy: "Inspect and propose changes without modifying the project.",
    modeling: "Modeling",
    manufacturing: "Manufacturing context",
    dfmGeneral: "DFM",
    dfmAdditive: "DFM · 3D printing",
    dfmSheetMetal: "DFM · Sheet metal",
    dfmMachining: "DFM · Machining",
    dfmCasting: "DFM · Casting",
    contextDetails: "Message context",
    contextButton: "Context",
    contextSources: (count: number): string => count === 1 ? "1 context source" : `${count} context sources`,
    effort: "Effort",
    effortOff: "Off",
    effortMinimal: "Minimal",
    effortLow: "Low",
    effortMedium: "Medium",
    effortHigh: "High",
    effortExtraHigh: "Extra high",
    effortMax: "Maximum",
    effortEffective: "effective",
    effortRequested: "requested",
    stopTurn: "Stop current turn",
    sendMessage: "Send message",
    dfmAutoRun: "DFM auto-run",
    dfmRun: "Run DFM",
    dfmNoPart: "No part is selected, so design-for-manufacture has nothing to evaluate.",
    dfmWriting: "Writing the project setting…",
    dfmRunning: "Running DFM…",

    /**
     * §7A.2's create affordances. Two, both explicit, and the profile is shown
     * before it is used — "a user who does not know their session cannot
     * delegate reads `scope_denied` as a broken product".
     */
    createOrchestrator: "New conversation",
    createPart: (part: string): string => `Ask about ${part}`,
    createTitle: "No session yet",
    /**
     * §7A.2's "where a part comes from, said out loud". The parts-empty state's
     * action creates an orchestrator session and focuses the composer, and the
     * copy names `create_part` as the mechanism, because "a blank canvas the
     * operator has to guess is filled by talking is the same defect as a
     * composer that is not there."
     */
    blankCanvas:
      "There is no part yet — ask an agent for one and it calls `create_part` to write the script.",
    blankCanvasAction: "Start a session",
    /**
     * Empty *session* copy when the project already has parts. The blank-canvas
     * sentence above is a lie on that path — a selected part and `part shelf`
     * context chips with "There is no part yet" is the defect.
     */
    noSessionSelectedPart: (part: string): string =>
      `No session yet, and ${part} is selected — start a session about it, or a project-wide one.`,
    noSessionHasParts:
      "No session yet — start one to work on a part of this project, or a project-wide one.",
    /** §15.30: a new *project* is out of reach from here, and is refused by name. */
    noProject:
      "A new project is `heph init` at a terminal; this server opens one that already exists.",
    /** §7A.2's profile line, composed from the server's own capability facts. */
    profileWhat: (profile: string, canDelegate: boolean, partScoped: boolean): string =>
      `A ${profile} session. It ${canDelegate ? "can delegate to part agents and" : "cannot delegate, and"} ${
        partScoped ? "may only address the part it is bound to" : "addresses every part in this project"
      }.`,
    /** §7A.2: there is no route that closes a session, and none is invented. */
    orphanNote:
      "Starting a session twice leaves an extra idle one, which costs nothing and cannot be closed from here.",
  },

  /**
   * §23.14 item 15: a **closed** copy vocabulary for both status axes, every
   * refusal reason, and the scope choice — no reason string constructed at a
   * call site. A refusal that a panel phrased for itself is a refusal that says
   * something slightly different in each place it appears, and §23.11's whole
   * point is that the vocabulary is closed and testable by enumeration.
   */
  providers: {
    title: "Model providers",
    // The `SIGN IN` eyebrow and its duplicate heading are STRUCK from the
    // rendered surface (§23.8, C13, 2026-09-02): the rail is ONE section,
    // titled once, with at most one resting eyebrow. No aria-label reads the
    // old string, so its key is gone rather than retained.
    /**
     * The rail at 800px cannot host the full configuration table, allowlist
     * note, and discovery explainer at once — those put Sign-in at ~3000px.
     * Details stay one click away; the compact row keeps the actions.
     */
    detailsShow: "Show configuration",
    detailsHide: "Hide configuration",
    /** §23.0: the empty state is an action, not a green checkmark. */
    emptyTitle: "No model provider yet",
    /**
     * The second sentence points at the remedies THIS PANEL actually offers.
     *
     * It used to open "Add a provider below", naming the attach control
     * directly beneath it — a control that posts `POST /providers/attach`,
     * which re-reads the very file this state exists to report missing and
     * cannot write one (J-web-stream-6). The panel's only control that puts a
     * provider into this project's configuration is discovery's adopt, so that
     * is what the sentence names, with the off-page route beside it.
     *
     * `addProvider` — the key this line used to precede — is GONE rather than
     * retained unused: §2.3 reserves that phrase for a control that writes
     * provider specs, and a copy key holding a reserved phrase with no consumer
     * is how the wrong label gets wired back in.
     */
    emptyBody:
      "This project has no provider configuration, so there is nothing to run a session against. " +
      "Use an existing subscription or sign-in from this machine below. No API key is needed for a Codex subscription.",
    configPath: "Configuration file",
    fileMode: "File mode",
    /** §23.2: a hand-authored file's mode is reported, never changed. */
    fileModeOpen:
      "This file is readable by other users on this machine. The workspace does not change the mode of a file it did not write.",
    allowlist: "Approved credential variables",
    /** §23.6: the one refusal without which this surface is an exfiltration path. */
    allowlistNote:
      "For environment-based API keys only; subscriptions do not need an entry. This list is prepared outside the workspace and is read-only here.",
    authSource: "Shared sign-in file",
    authSourceLinked:
      "Using your existing sign-in is normal: no API key or new login is needed. Manage this sign-in in the app that created it. Disconnecting here leaves that app signed in.",
    linkedWriteNote: "Sign-in changes are disabled while this project shares a credential file. Manage the sign-in in its original app, or disconnect it under configuration first.",
    unlink: "Disconnect shared sign-in",
    codexSubscription: "Codex subscription",
    subscriptionSignIn: "Sign in again",
    models: "Configured models",
    egressHosts: "Acknowledged outbound hosts",
    egressNote:
      "Every turn against one of these hosts sends model geometry, script source and transcript to it. This list is kept on disk and printed when the server starts.",
    adopted: "Adopted sources",
    /** §4.4/§6.3: a blank field never stands in for "not known". */
    noneRecorded: "None recorded",

    /** §23.8 axis 1 — what would I have to change to change this? */
    source: {
      label: "Credential",
      none: "None",
      env: "Environment variable",
      serve: "This server only",
      project: "Saved in this project",
      linked: "Shared from an existing sign-in",
    },
    /** §23.8 axis 2 — does it work? Never collapsed into axis 1. */
    health: {
      label: "Last seen",
      unused: "Not used yet",
      accepted: "Accepted",
      rejected: "Rejected",
      expired: "Expired",
      unreachable: "Unreachable",
      rate_limited: "Rate limited",
    },
    /** §23.8: "The panel renders 'accepted 14:32', never 'connected'." */
    healthNever: "Nothing has used this credential yet.",
    healthStale: "Last observed",
    availability: "Runtime setup",
    available: "Ready to use",
    availabilityUnknown: "Not checked yet",
    unavailable: "Setup needs attention",
    unavailableNote:
      "This provider could not be set up. Check its configuration; no other provider will be used in its place.",
    modelUnavailableNote:
      "The configured models are not in this server's bundled catalog. Update the bundled agent or correct the configured models; replacing your sign-in will not fix this.",
    partialAvailability: "Ready with model limitations",
    partialAvailabilityNote:
      "Some configured models are not supported by this bundled agent. Known models can still be used; unsupported models remain listed in configuration.",
    modelUnsupported: "Not supported by this bundled agent",

    add: {
      title: "Add provider",
      methodFirst: "How do you want to connect? Choose this before choosing a provider.",
      subscription: "Subscription",
      apiKey: "API key",
      chooseProvider: "Choose provider",
      chooseSubscription: "Providers offering subscription sign-in",
      chooseApiKey: "Providers accepting a pasted API key",
      loading: "Loading providers from the agent runtime…",
      none: "No unregistered provider offers this method in the current runtime.",
      alreadyRegistered: "This provider is already in the project.",
      back: "Back",
    },

    signIn: "Sign in",
    signOut: "Sign out",
    rotate: "Replace key",
    replaced: "Replaced the credential that was",

    /** §23.7: a credential change is not a hot swap, and this never implies it is. */
    runsInFlight: (count: number) =>
      `Applying this restarts the agent and ends ${count} turn${count === 1 ? "" : "s"} that ${count === 1 ? "is" : "are"} running now.`,
    runsInFlightConfirm: "End them and continue",

    discover: {
      title: "Already on this machine",
      action: "Look for existing sign-ins",
      /**
       * §23.8 (C14): the discover control's resting caption — ≤ 20 words,
       * naming BOTH halves of the §23.5 contract (reads the home directory
       * only on press; nothing found is used until adopted). A deliberate,
       * recorded exception to §0.2b's quiet resting path: what a control will
       * read off the machine is a fact the operator is entitled to before the
       * press. The negative half is tested — a caption that grows past 20
       * words fails the build.
       */
      caption: "Reads your home directory only when pressed. Nothing found is used until you adopt it.",
      /** §15.41: nothing here runs on mount, on a timer, or on hover. */
      note:
        "This reads your home directory only when you press the button, and only to list what it finds. Nothing is used until you adopt it.",
      empty: "Nothing found to offer.",
      adopt: "Use this one",
      /** §23.5: the four fields, and nothing derived from a secret. */
      sourcePath: "Found in",
      models: "Models",
      subscriptionNote: "Uses the existing sign-in without copying it. No API key is needed. You can disconnect this project later without signing out the original app.",
      kind: {
        pi_auth: "An existing subscription or sign-in",
        providers_json: "An existing provider configuration",
        local_endpoint: "A model server on this machine",
      },
      adopted: "Adopted. It is now named in this project's configuration file.",
    },

    dialog: {
      title: "Sign in to a provider",
      keyLabel: "API key",
      /** §23.3: no `name` a password manager would save under a wrong identity. */
      keyHint: "Pasted into this server only. It is never shown again and never sent anywhere else.",
      scopeLabel: "Where should this key live?",
      /** §23.2: no default. The operator picks, or the server refuses by name. */
      scopeNote: "There is no default. Choose one.",
      scope: {
        serve: "This server only",
        serveNote: "Held in memory. Restarting the server forgets it.",
        project: "This project",
        projectNote: "Written to this project's credential file, readable only by you.",
      },
      endpointLabel: "Endpoint",
      endpointHint: "A local endpoint must be an address on this machine, not a name.",
      egressLabel: "Type the host to confirm outbound traffic",
      /** §23.4: said before the operator clicks, not after they wonder. */
      subscriptionTitle: "Sign in with a subscription",
      subscriptionDisclosure:
        "Your provider will list this sign-in under the name of the agent library this server embeds, not under Hephaestus. This server never refreshes the token — the library does.",
      deviceCode: "Enter this code",
      deviceCodeOpen: "Open the sign-in page",
      pasteLabel: "Paste the address you were redirected to",
      pasteHint:
        "The redirect goes to an address nothing is listening on, so the browser will show an error. Copy what is in its address bar and paste it here.",
      submit: "Sign in",
      cancel: "Cancel",
      waiting: "Waiting for you to finish in the other tab…",
    },

    /** Every §23.11 reason, phrased once. Nothing is built at a call site. */
    refusal: {
      agent_unavailable: "There is no agent runtime attached to this server yet.",
      allowlist_not_web_writable:
        "The approved-variable list and the borrowed-credential path are prepared outside the workspace and cannot be written from this page.",
      auth_source_linked:
        "This project's credential file is a link into another file. Remove the link before signing in or out.",
      authorization_expired: "That sign-in is no longer valid. Start it again.",
      authorization_input_malformed:
        "That does not look like a redirect address or an authorization code.",
      authorization_state_mismatch:
        "That authorization did not match the one this server started. Nothing was changed.",
      credential_expired: "The stored credential has expired.",
      credential_not_allowlisted:
        "This provider reads its key from a variable that is not on the approved list, and this page cannot add one.",
      credential_rejected: "The provider rejected the credential.",
      credential_scope_required: "Choose where the key should live.",
      discovery_source_unknown: "That offer is no longer current. Look again.",
      egress_not_acknowledged: "Type the host name to confirm outbound traffic to it.",
      endpoint_not_loopback: "A local endpoint must be an address on this machine, not a name.",
      login_already_in_progress: "A sign-in for this provider is already under way.",
      model_unknown: "The provider does not offer that model.",
      not_loopback: "Provider settings are only available when the server is bound to this machine.",
      path_not_web_writable: "This page cannot name a file for the server to read.",
      provider_already_registered: "This provider is already in the project.",
      provider_catalog_empty: "This provider has no models in the current runtime catalog.",
      provider_not_authenticated: "This provider has no credential yet.",
      provider_rate_limited: "The provider is rate limiting this account.",
      provider_unknown: "No such provider.",
      provider_unreachable: "The provider could not be reached.",
      runs_in_flight: "A turn is running. Applying this would end it.",
      unsupported_auth_type: "The provider does not offer that way of signing in.",
    },
  },

  /**
   * §7A.8's attach vocabulary, in a SURFACE-NEUTRAL namespace (J-web-stream-6).
   *
   * It used to live under `composer`, so the providers panel — which posts the
   * same route, a few inches away on the same screen — could not reach it and
   * fell through to the server's raw `f"{cause}: {detail}"` string, rendering
   * `no_provider_config: no provider config at <path>` inside a `role="alert"`.
   * One route, one cause vocabulary, one place: both surfaces read these.
   */
  attach: {
    /**
     * The closed `cause` vocabulary (`api/attach.ts::ATTACH_CAUSES`), one
     * COMPLETE sentence each.
     *
     * Two of them used to end in a colon, because the composer prints the
     * configuration path directly beneath them. That worked on one surface and
     * left a dangling colon on the other the moment this vocabulary became
     * shared (J-web-stream-6), so the path now carries its own label
     * (`pathLabel`) and every sentence here stands alone.
     */
    cause: {
      no_provider_config: "No provider configuration was found.",
      provider_config_invalid: "The provider configuration could not be read.",
      node_missing: "Node is not installed, and the agent runtime needs it.",
      node_too_old: "The installed Node is older than the agent runtime needs.",
      sidecar_failed: "The agent runtime failed to start.",
      auth_link_refused: "The configured credential could not be linked.",
      detached: "The agent runtime was detached from this server.",
    },
    /**
     * §7A.8's obligation: the refusal NAMES the file the server looked for. The
     * label is separate from the cause sentence so the path can be printed by a
     * surface that has room for it and omitted by one that does not, without
     * either surface owning a fragment of the other's sentence.
     */
    pathLabel: "The server looked for it at:",
    /**
     * The label of `POST /providers/attach`'s control, on BOTH surfaces.
     *
     * The rail called it "Add a provider" and the composer "Attach a runtime"
     * for one call (J-web-stream-6). §2.3's route table says this route creates
     * a *runtime* from configuration that already exists and cannot create
     * configuration, so "Add a provider" was a promise the route cannot keep;
     * that phrase is reserved for a control that writes provider specs.
     */
    action: "Attach a runtime",
    /** What the press does — §4.7: a control names its own effect. */
    actionTitle:
      "Re-reads the provider configuration the server already looked for and starts an agent runtime from it. It writes no files and creates no configuration.",
    how: "Write a provider configuration at that path and restart the server, or run `heph agent` once to create one. This page does not write credential files.",
    /**
     * The disclosure summary for a cause whose `detail` carries something the
     * mapped sentence does not (§4.7's disclosure recipe; see
     * `api/attach.ts::attachDetailAdds`). Never a fourth bare paragraph.
     */
    detailLabel: "What the server reported",
  },

  errors: {
    title: "The server refused this request",
    unauthorized:
      "The token this page holds was not accepted. Paste a new #t= value from the address the server prints, or restart the server and reopen its address.",
    retry: "Try again",
    reason: "Reason",
  },
} as const;

export type Copy = typeof copy;
