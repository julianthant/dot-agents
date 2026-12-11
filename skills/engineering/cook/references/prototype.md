# Prototype

**You own the decision, not the code. The prototype is a throwaway instrument.** The real build follows the feature playbook.

This is the one playbook where "smallest change" and the verification bar invert: speed over polish, no planning, no tests. The rigour is in picking the right design cheaply. Propose variations the operator did not ask for.

1. Name the decision the prototype exists to make: which layout, interaction or density, or for an empirical fork which behaviour, timing or approach. No decision means no prototype.
2. When the design space is open, gather prior art and let the operator pick directions before building. Skip when the direction is set.
3. Build in an isolated scratch directory outside production source. For a visual decision, the lightest stack that renders the idea. For a behaviour or timing decision, the smallest script that exercises the question.
4. Put alternatives behind one switcher, each variant labelled.
5. Observe on the matching surface: a screenshot of each variant, or the logged timing or printed output. The observation is the test.
6. Present the alternatives, the trade-offs and a recommendation.

**Reply:** the variants, the evidence, the trade-offs, your recommendation and the scratch path. Say plainly that the prototype is throwaway.
