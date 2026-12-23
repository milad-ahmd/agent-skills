#!/usr/bin/env bash
# Install milad-ahmd agent skills.
#   curl -fsSL https://raw.githubusercontent.com/milad-ahmd/agent-skills/main/install.sh | bash               # all skills
#   curl -fsSL https://raw.githubusercontent.com/milad-ahmd/agent-skills/main/install.sh | bash -s -- a11y-fixer sql-optimizer
#   curl -fsSL https://raw.githubusercontent.com/milad-ahmd/agent-skills/main/install.sh | bash -s -- --pack creator
#   ... | bash -s -- --list
# Env: SKILLS_DIR (default ~/.claude/skills). Use SKILLS_DIR=.claude/skills for a project-local install.
set -euo pipefail

USER_NAME="milad-ahmd"
ALL=(readme-glow-up pr-reviewer-pro commit-craft test-gap-hunter dependency-doctor env-secrets-guard dockerize-anything changelog-from-git codebase-explainer a11y-fixer sql-optimizer launch-post-writer landing-page-roaster migration-wizard api-to-sdk screenshot-to-component meeting-notes-to-tickets instagram-growth-manager tiktok-viral-creator youtube-seo-optimizer youtube-script-writer content-repurposer social-media-calendar hook-generator ad-copy-generator seo-blog-writer email-campaign-writer brand-voice-guide competitor-spy influencer-outreach social-analytics-reporter social-media-manager roast-my-github startup-idea-validator codebase-time-machine ai-slop-detector agent-memory-keeper skill-creator-pro cost-cutter incident-commander app-store-optimizer skills-doctor gh-actions-auditor prompt-injection-scanner bug-detective demo-recorder e2e-flow-tester plan-griller merge-conflict-resolver agent-guardrails architecture-doctor ui-taste tdd-loop skill-finder terse-mode durable-agent-workflows issue-triage domain-modeler pre-commit-setup dev-wrapped tech-debt-receipt github-portfolio name-checker commit-roast bus-factor dependency-weigh-in repo-card dead-code-funeral repo-diet copy-paste-detector codebase-valuation agent-wrapped shell-wrapped stack-roast repo-tier-list website-security-check job-matcher github-to-resume resume-diagnoser resume-recruiter resume-rewriter resume-hiring-manager ai-code-census code-rings dev-personality meeting-wrapped threat-modeler code-vuln-hunter api-auth-auditor iac-security-check package-vetter surgical-coder roast-my-code claude-md-doctor distinctive-frontend code-confessions pr-wrapped readme-fact-check supabase-rls-auditor page-weight-roast ci-receipt typo-hunter license-audit)

# Role-based packs
pack_skills() {
  case "$1" in
    indie-hacker)   echo "startup-idea-validator landing-page-roaster launch-post-writer readme-glow-up app-store-optimizer seo-blog-writer social-media-manager cost-cutter commit-craft demo-recorder ui-taste name-checker github-portfolio repo-card website-security-check distinctive-frontend readme-fact-check supabase-rls-auditor page-weight-roast" ;;
    creator)        echo "social-media-manager instagram-growth-manager tiktok-viral-creator youtube-seo-optimizer youtube-script-writer content-repurposer hook-generator social-media-calendar social-analytics-reporter ai-slop-detector" ;;
    marketer)       echo "social-media-manager brand-voice-guide ad-copy-generator email-campaign-writer seo-blog-writer competitor-spy influencer-outreach social-analytics-reporter hook-generator landing-page-roaster" ;;
    local-business) echo "social-media-manager instagram-growth-manager social-media-calendar brand-voice-guide" ;;
    startup-cto)    echo "pr-reviewer-pro incident-commander cost-cutter env-secrets-guard dependency-doctor migration-wizard test-gap-hunter dockerize-anything codebase-explainer agent-memory-keeper gh-actions-auditor prompt-injection-scanner plan-griller bug-detective architecture-doctor agent-guardrails issue-triage domain-modeler bus-factor website-security-check stack-roast threat-modeler api-auth-auditor iac-security-check pr-wrapped supabase-rls-auditor ci-receipt license-audit" ;;
    developer)      echo "pr-reviewer-pro commit-craft test-gap-hunter env-secrets-guard dependency-doctor dockerize-anything changelog-from-git codebase-explainer sql-optimizer migration-wizard api-to-sdk agent-memory-keeper gh-actions-auditor bug-detective e2e-flow-tester plan-griller merge-conflict-resolver tdd-loop architecture-doctor agent-guardrails durable-agent-workflows issue-triage pre-commit-setup domain-modeler dead-code-funeral copy-paste-detector repo-diet code-vuln-hunter package-vetter surgical-coder claude-md-doctor readme-fact-check ci-receipt typo-hunter" ;;
    skill-builder)  echo "skill-creator-pro skills-doctor agent-memory-keeper prompt-injection-scanner skill-finder claude-md-doctor" ;;
    fun)            echo "roast-my-github codebase-time-machine landing-page-roaster ai-slop-detector dev-wrapped tech-debt-receipt commit-roast bus-factor dependency-weigh-in dead-code-funeral repo-diet copy-paste-detector codebase-valuation agent-wrapped shell-wrapped stack-roast repo-tier-list ai-code-census code-rings dev-personality meeting-wrapped roast-my-code code-confessions pr-wrapped page-weight-roast ci-receipt" ;;
    security)       echo "env-secrets-guard gh-actions-auditor prompt-injection-scanner agent-guardrails dependency-doctor website-security-check threat-modeler code-vuln-hunter api-auth-auditor iac-security-check package-vetter supabase-rls-auditor license-audit" ;;
    job-seeker)     echo "job-matcher github-to-resume resume-diagnoser resume-recruiter resume-rewriter resume-hiring-manager github-portfolio" ;;
    *) return 1 ;;
  esac
}
# Skills merged into another skill; old names still install the new home
renamed() {
  case "$1" in
    linkedin-growth-manager|x-twitter-growth-manager|facebook-page-manager|pinterest-growth-manager|threads-growth-manager|reddit-marketing-agent|telegram-channel-manager|whatsapp-business-agent|google-business-profile-manager) echo social-media-manager ;;
    *) echo "$1" ;;
  esac
}
PACKS="indie-hacker creator marketer local-business startup-cto developer skill-builder fun job-seeker security"
DEST="${SKILLS_DIR:-$HOME/.claude/skills}"

command -v git >/dev/null || { echo "git is required" >&2; exit 1; }

SKILLS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --list) echo "Skills (${#ALL[@]}): ${ALL[*]}"; echo; for p in $PACKS; do echo "pack $p: $(pack_skills $p)"; done; exit 0 ;;
    --pack) shift; list="$(pack_skills "${1:-}")" || { echo "Unknown pack '${1:-}'. Packs: $PACKS" >&2; exit 1; }; for x in $list; do SKILLS+=("$x"); done ;;
    *) SKILLS+=("$1") ;;
  esac
  shift
done
[[ ${#SKILLS[@]} -gt 0 ]] || SKILLS=("${ALL[@]}")

mkdir -p "$DEST"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

# Fetch the whole collection once (all skills live in this repo under skills/)
REPO_DIR="$tmp/agent-skills"
git clone -q --depth 1 "https://github.com/$USER_NAME/agent-skills.git" "$REPO_DIR" || { echo "Download failed" >&2; exit 1; }

ok=0
for s in "${SKILLS[@]}"; do
  if [[ "$(renamed "$s")" != "$s" ]]; then
    echo "→ $s is now part of $(renamed "$s")"; s="$(renamed "$s")"
  fi
  if ! printf '%s\n' "${ALL[@]}" | grep -qx "$s"; then
    echo "✗ unknown skill: $s (available: ${ALL[*]})" >&2; continue
  fi
  if [[ -d "$REPO_DIR/skills/$s" ]]; then
    rm -rf "${DEST:?}/$s"
    cp -R "$REPO_DIR/skills/$s" "$DEST/$s"
    echo "✓ $s"; ok=$((ok+1))
  else
    echo "✗ failed to download $s" >&2
  fi
done

echo
echo "Installed $ok skill(s) into $DEST"
echo "⭐ Like them? Star https://github.com/$USER_NAME/agent-skills"
