# Controlled upstream upgrades

Upgrades are review events, never background dependency maintenance.

1. Fetch without merging: `git fetch --tags upstream`.
2. Choose an upstream release tag and resolve both identities: `git rev-parse <tag>` and `git rev-parse <tag>^{commit}`. Reject mutable branches and abbreviated SHAs in lockfiles.
3. Create a dedicated upgrade branch. Review the release notes and `git diff <old-commit>..<new-commit>` for the Realtime server, VAD/STT handlers, LLM backend, dependency declarations, and tests.
4. Merge the exact commit while preserving ancestry. Resolve conflicts in favor of upstream first, then reapply only still-needed entries from `PATCHES.md`.
5. Update `UPSTREAM.lock.toml`, the duplicate provenance fields in `models/models.lock.toml`, and the patch inventory in the same change.
6. Refresh one direct dependency at a time where possible with `uv lock --upgrade-package <name>`. A wholesale `uv lock --upgrade` requires an explicit dependency-upgrade review. Never hand-edit `uv.lock`.
7. Revalidate model revisions and licenses from their primary repositories. Confirm the current Ollama manifest digest and Kokoro image ID; changing either is a separate artifact upgrade, not a tag-only edit.
8. Run `make verify` on both declared platforms in CI, then `make test-upstream`. Step 2 will add live model and end-to-end audio gates before any runtime upgrade is accepted.
9. Record notable incompatibilities and rollback instructions in the upgrade pull request. Rollback means returning source, lockfile, model pins, and service identities together.

The root direct-dependency policy is: exact pins for the Python minor, uv, Torch/MLX numerical stack, and known fragile upstream integrations; bounded compatible ranges for ordinary libraries; exact transitive resolution in the committed lock. Dependabot/Renovate-style automatic merging is out of scope.
