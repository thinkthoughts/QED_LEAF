import Lean
/-!
QED_LEAF InfoView adapter (M5/M6 skeleton).

A thin, version-pinned panel widget for `vscode-lean4`. It shows three rows,
visually distinct and never merged:

  Lean status     — live, from the server's own diagnostics
  Advisor status  — QED_LEAF lints/advisories, each with a code action
  Release status  — the last QED_LEAF certificate for this target, or STALE

Editing any file in a target's import closure flips Release status to STALE
(computed by digest, outside Lean). The full Gate never runs on a keystroke;
"Verify snapshot" runs it on the saved tree or in CI.

The user-widget API is explicitly unstable, so this file is deliberately
minimal and isolated behind the panel; the release status it displays is read
from a certificate file the Gate wrote, never recomputed here. A code action
proposed by the Advisor is a DRAFT: it becomes valid only when Lean elaborates
it and release-approved only after the whole Gate passes. Code actions must
refuse edits inside protected ranges (theorem statements, protected defs,
policy files, permitted lists, reviewer decisions).
-/
open Lean Server

structure QedLeafPanelProps where
  uri : String
  deriving FromJson, ToJson

@[widget_module]
def qedLeafPanel : Widget.Module where
  javascript := "
    import * as React from 'react';
    export default function (props) {
      // Rows are placeholders; a production panel calls a @[server_rpc_method]
      // to read the latest certificate and the advisor findings for props.uri.
      const row = (label, value, cls) => React.createElement('div', {className: cls},
        React.createElement('b', null, label + ': '), value);
      return React.createElement('div', {style:{fontFamily:'sans-serif'}},
        row('Lean status', 'live, checked source', 'lean'),
        row('Advisor status', 'see QED_LEAF findings (drafts; never a release)', 'advisor'),
        row('Release status', 'read from the last QED_LEAF certificate; STALE if the closure changed', 'release'));
    }
  "
