# Commit guard

A versioned pre-commit hook that blocks accidental commits of secrets or
private/runtime files (defense-in-depth on top of .gitignore).

## One-time setup per clone
    git config core.hooksPath .githooks

That is already configured in the original clone. Run it once on any new
clone (e.g. a second machine).

Checks staged changes for forbidden paths (data/, secrets/, source/, tools/,
config.json, *.bundle/.apk/.so/.jks ...) and for real secrets in added lines
(decodable JWTs, PEM keys, gh_/AKIA/AIza/xox tokens, long Bearer tokens, real
da2- AppSync keys). Placeholders and test fixtures pass.

Override for a deliberate commit: git commit --no-verify