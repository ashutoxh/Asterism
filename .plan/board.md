# Relationship board design

Design targets for the relationship map. The [product plan](README.md) describes the current workspace and the [verification record](acceptance.md) documents tested interactions.

## Workspace layout

```text
┌──────────────────────────────────────────────────────────────────┐
│ Project title     Search the investigation       Filters · As of │
│ Map · Findings · Sources · Research log                         │
├────────────────┬───────────────────────────┬─────────────────────┤
│ Scope &        │                           │ Selected finding    │
│ questions      │    Unobstructed board     │ Claim + qualifiers  │
│                │    Named groups           │ Exact excerpt       │
│ Run & coverage │    Cards and threads      │ Source + history    │
├────────────────┴───────────────────────────┴─────────────────────┤
│ Legend          Visible findings / eligible findings      Fit   │
└──────────────────────────────────────────────────────────────────┘
```

The desktop evidence drawer docks beside the board and collapses when the user needs the full canvas. At narrow widths, search and Findings lead to the same detail in a full-width view. Preserve selection, filters and scroll or board position when returning.

The opening board shows the investigated work or question and named groups with their visible and eligible counts. Cluster counts reflect the selected scope, filters, permissions and as-of time. Show whether a group is collapsed or filtered. A compact coverage panel lists questions as answered under available evidence, partial, unresolved, conflicted, inaccessible or deferred, with exclusions shown explicitly in the scope.

The board’s **As of** control filters by relationship date within the selected investigation revision. A separate **Project history** control opens what the project had published in a saved revision. Show the selected date and revision when either is active. Both views apply current evidence access. [Historical query contract](contract.md#historical-queries)

## Cards, threads and color

Use a charcoal canvas, neutral cards and a restrained categorical spectrum. Keep the screenshot’s pinboard structure through named groups, portrait tiles and fine threads. Set labels on opaque surfaces so they stay readable where lines cross. Start with **Instrument Sans** for the workspace and cards, with system and script-appropriate fallbacks for multilingual names.

| Palette token | Proposed value | Where it appears |
| --- | --- | --- |
| Canvas | `#11151C` | Board background. |
| Card and label surface | `#1C2430` | Entity cards, group headers and thread labels. |
| Primary and secondary text | `#F1F5F9` / `#B7C4D3` | Names, relationship verbs and supporting metadata. |
| Quiet connector | `#7C899B` | Unselected context edges that remain visible. |
| Story and source versions | `#5EEAD4` teal | Version lineage and narrative relationships. |
| Adaptations and credits | `#C4B5FD` violet | Adaptation lineage, portrayal, production and other credits. |
| Organizations and ownership | `#93C5FD` blue | Subsidiaries, holdings and ownership interests. |
| Financing, rights and results | `#FCD34D` amber | Financing terms, rights agreements and commercial observations. |

The cool hues group related subject matter. Warm amber distinguishes financing where professional and financial paths meet. Use hue for the relationship family and repeat it in the legend, group key and filter labels. Keep card identity neutral when it spans several families. Keep group fills quiet and reserve brighter strokes and an outline for selection. In grayscale, a readable verb, arrowhead and family label still explain each connection. The proposed opaque colors give 14.26:1 primary and 8.81:1 secondary text contrast on cards. The quiet connector has 5.15:1 contrast on the canvas. Rendered states remain to be tested.

The Phase 10 fixture board uses cool ink `#10141C`, dashed amber `#F4C776` for announced targets, and solid teal `#79DFC8` for confirmed receipts. The line patterns, labels and legend distinguish the two financing states in grayscale. [Rendered checks and measured contrast](acceptance.md#phase-10-offline-board-verification)

- **Identity.** Every card shows the full supported display name and a visible type label. Add a disambiguator where needed, such as medium, edition, company jurisdiction or credited role. Entity icons complement the labels. A character and the performer portraying them have distinct cards.
- **Photos.** Place a consistent thumbnail beside the permanent name when a permitted portrait can be tied to the correct real person. Record depicted identity, source, attribution, permission and review. Preserve the card footprint with a text-first, type-icon treatment if a suitable photo is missing, ambiguous, restricted or unavailable. Provide an accessible card name with or without a thumbnail. Credit details remain reachable from the node.
- **Relationships.** Use typed arrows with verbs such as `portrayed`, `produced` or `owns a stake in`. Show verb labels on the selected neighborhood and when there is room elsewhere. A keyboard or pointer selection exposes the same text in Findings. Collapse parallel edges into a labeled count where needed, with each claim individually selectable. Stroke width stays constant for financial relationships in the first release.
- **Claim context.** Use visible text for `Reported`, `Disputed`, `Historical`, `Derived` and event states such as `Proposed` or `Completed`. Use a dashed line for historical edges in history views and a labeled conflict marker for disputes. Multiple qualifiers can appear together. Unknown amounts appear as text in the finding, and unresolved questions appear in coverage. Candidates are available through authorized review.

A synthetic path shows the thread colors along a financing branch.

```text
[Alex Example · Person] ── owns an interest in ──▶ [Example Holdings · Organization]
                                     blue
    [Example Holdings] ── owns ──▶ [Studio A · Organization]
                           blue
             [Studio A] ── produced ──▶ [Project B · Work]
                              violet
            [Project B] ── has announced target ──▶ [Up to ₹100 crore · Proposed]
                                      amber
```

## Explore and search

1. **Overview.** Open on the focus work and collapsed, named groups. Fit, zoom controls and a reset action supplement pan and zoom gestures. Expansion reveals existing published results first and keeps previous node positions. A separate “Research this branch” action proposes a bounded question under the scope policy.
2. **Focus.** Select a card to reveal its immediate connections, highlight its neighborhood and show identity details with evidence links. Select a thread to show the exact claim, direction, attribution, dates and evidence in one activation. The evidence item links to the original locator and shows retained context.
3. **Path.** “Why are these connected?” returns a bounded, inspectable chain of eligible claims. It shows the stored direction, date and evidence on each step. A path linking an owner to a producer answers a different question from a claim that the owner funded a particular project. A clear empty state shows when no eligible path was found under the selected scope and date.
4. **Search.** Search names, titles, supported aliases, native scripts, relation verbs, source metadata and authorized excerpts. Group results into entities, findings and sources, with matched terms, types, versions and dates. Rank exact name and alias matches first. Case and diacritic matching preserve the original display form. Keep ambiguous matches separate. Provide filters for group, entity or relation type, date and evidence status. If view filters hide a matching record, identify the filter and offer an explicit reveal. Authorization and as-of constraints apply to result content, snippets and counts.
5. **Findings.** Offer a structured list or table of subject, relationship, object/value, qualifiers, dates and evidence access. Share record IDs, selection and filters with the map. Private deep links open the authorized record and revision. Saving preserves layout, focus and filters, with explicit relayout available.

## Accessibility and usability checks

Use semantic controls, visible focus and named regions. Support keyboard search, filtering, navigation, selection, expansion and zoom controls, with predictable drawer focus and return. The Findings view provides the complete search, selection, path and evidence workflow using standard keyboard and screen-reader controls. Render multi-step paths as ordered text, and use reduced-motion settings for transitions and layout movement.

Plan for readable text and focus indicators, grayscale and common color-vision simulations, large text, narrow-width reflow and browser zoom. Aim for at least 4.5:1 contrast for normal text and 3:1 for meaningful graphical boundaries and controls in their actual rendered states. Test selected, muted and historical states on the final surfaces. Ensure that evidence is readable without dragging the board or interpreting hue. [Board acceptance tasks](acceptance.md#board-and-search-evaluation)
