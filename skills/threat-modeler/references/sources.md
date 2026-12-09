# Sources

Each page below was fetched and checked in December 2026. Anything not covered here is labelled in SKILL.md or `scripts/map_surface.py` as this skill's heuristic.

| Claim in this skill | Source and what it says |
|---|---|
| The four questions (what are we working on, what can go wrong, what are we going to do about it, did we do a good enough job) | OWASP Threat Modeling Cheat Sheet, https://cheatsheetseries.owasp.org/cheatsheets/Threat_Modeling_Cheat_Sheet.html. It cites them from the Threat Modeling Manifesto and uses them as its four phases. |
| STRIDE categories and the property each violates (Spoofing: authentication, Tampering: integrity, Repudiation: accounting, Information disclosure: confidentiality, Denial of service: availability, Elevation of privilege: authorization) | The same cheat sheet, STRIDE table. It also recommends STRIDE as the place to start for technical designs. |
| STRIDE category definitions, non-repudiation | Microsoft Threat Modeling Tool, "Threats", https://learn.microsoft.com/en-us/azure/security/develop/threat-modeling-tool-threats |
| Data-flow diagrams with trust boundaries, data stores, processes and external entities | OWASP cheat sheet, system modeling section: DFDs are the most common approach, and the model should show trust boundaries, data flows, data stores, processes and external entities. |
| Diagram, identify threats, plan mitigations, validate | Microsoft Learn, "Microsoft threat modeling tools", https://learn.microsoft.com/en-us/azure/security/develop/threat-modeling-tool. It describes the SDL approach in these four steps. |
| Rank by likelihood × impact | OWASP cheat sheet: "ranking should be based on the mathematical product of an identified threat's likelihood and its impact". It also notes that both are hard to estimate. **Heuristic:** the 1-to-3 scale for each is this skill's choice. |
| Re-run on change (step 6) | OWASP cheat sheet: a threat model "should be maintained, updated and refined alongside the system". |
| Turning fixes into verifiable requirements | OWASP Application Security Verification Standard, https://asvs.owasp.org/ (5.0.0, May 2025). It is a list of security requirements for designing, developing and testing web applications. It is useful when a fix needs a precise requirement to test against. |

## Heuristics (not from any standard)

- Every pattern in `map_surface.py` (which frameworks it knows, `dynamic URL` as the SSRF signal, which env var names count as data stores, skipping test folders).
- Abuse cases written as Given / When / Then, one per threat with a missing or partial mitigation.
- "About 15 nodes" as the point to split a diagram.
