# Releasing

`uv run release <minor|patch>` makes a version of `origin/main`. [ADR 0001](adr/0001-work-lands-on-main-and-production-takes-only-a-released-version.md) has the reasons.

## Set up once

Only the owner can do these, in this order.

1. **Trust this repository on PyPI.** At <https://pypi.org/manage/account/publishing/>, add a pending GitHub publisher: PyPI project `postbundle`, owner `RubenAmaury`, repository `postbundle`, workflow `publish.yml`, environment `pypi`. Check: it is listed under "Pending publishers". A pending publisher does not reserve the name; the first release does.
2. **Create the `pypi` environment.** At <https://github.com/RubenAmaury/postbundle/settings/environments/new>, name it `pypi`, then under "Deployment branches and tags" choose "Selected branches and tags" and add the tag rule `v*`. Check: `gh api repos/RubenAmaury/postbundle/environments/pypi --jq .name` prints `pypi`.
3. **Protect version tags.** At <https://github.com/RubenAmaury/postbundle/settings/rules/new?target=tag>, name it `version tags`, set it to Active, target the tag pattern `v*`, and turn on "Restrict updates", "Restrict deletions" and "Block force pushes". Check: `gh api repos/RubenAmaury/postbundle/rulesets --jq '.[].name'` prints `version tags`.
4. **Tag the baseline.** The release command never invents the first version, it only counts up from one. `production` is still at a commit from before the package existed, so this publishes nothing:

   ```sh
   git fetch origin
   git tag -a v0.0.0 origin/production -m "Baseline: nothing released yet"
   git push origin v0.0.0
   ```

   Check: `uv run release minor --dry-run` prints every step up to `gh release create v0.1.0`.

## Release

1. Run the live check on your own test accounts, with private or draft posts only.
2. Run `uv run release minor` after a finished feature, or `uv run release patch` for anything else. Add `--dry-run` to see every step first.
3. Check the publish run (`gh run list --workflow publish.yml --limit 1`), then the package: `uvx --refresh postbundle@latest version` prints the new version.

The command runs every test layer on the commit, pushes `release/vX.Y.Z`, opens its pull request into `production`, waits for the scanners and the gate, merges, tags the commit and creates the GitHub release with the commit subjects as notes. The tag starts `publish.yml`, which builds the package with the tag's version and publishes it.

## When something fails

- **A step of the command:** it prints what is done and one command that resumes. When the fix is a new commit, land it and run the release again; it moves the open pull request to that commit.
- **The publish run:** fix the cause on GitHub or PyPI and re-run it (`gh run rerun <id> --failed`). PyPI never takes the same version twice.
- **A bad version is on PyPI:** yank it at <https://pypi.org/manage/project/postbundle/releases/> and release a patch.

## Hotfix while `main` holds unreleased work

Cut `fix/<slug>` from the latest tag, push it, run `uv run release patch origin/fix/<slug>`, then merge that branch into `main` with a real merge, not a squash: the next version must descend from this one.
