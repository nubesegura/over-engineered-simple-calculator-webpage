# Architecture scenarios page generator

Sources of `docs/architecture-scenarios.html`, the offline page that animates what is built today: page load through
CloudFront, sign-in through the BFF and Cognito, the calls to the backends of other repositories, session renewal and
sign-out, rejected requests, failures and alarms, the certificate and the users, a release, and the stacks with a table
of every resource of the templates.

| File | What it holds |
|---|---|
| `layout.py` | Canvas size, the shared zones (internet and GitHub, other repositories, AWS account, global services, us-east-2, us-east-1) and the slots where nodes may sit. |
| `scenes.py` | Nodes, edges and steps of scenes 1 to 8. Each node and edge belongs to one scene; the build hides the others. |
| `stacks.py` | Stacks scene (placement, step texts, links between stacks) and the purpose of every resource of every template, with the node that shows it. |
| `icons/` | Official AWS Architecture Icons (release 07312025), copied byte for byte from the icon registry; file name = registry key. Never edit, recolour or crop them. |
| `engine.html` | The scenario animation engine (layout, playback, themes, resource table). Vendored as is; the data is injected. |
| `build.py` | Checks the data against `templates/stacks.json`, the templates (the root stack and its nested stacks) and `scripts/cfn_deploy.py`, and writes the page. |

## Regenerate

From the repository root. Standard library only (the templates are read line by line, block style with two-space
indentation; another shape fails the build):

```bash
python scripts/diagrams/architecture/build.py          # writes docs/architecture-scenarios.html
python scripts/diagrams/architecture/build.py --check  # exit 1 if the committed page is stale
```

The build fails (and writes nothing) when a template resource (root, nested or certificate stack) has no row in
`stacks.py` (or a row names a resource that no longer exists), when the stack links differ from the root template
(nested parameters with `!GetAtt`, and root parameters the deploy script fills from the output of another stack; the
templates have no exports), when a stack reads one deployed after it, when a step names a node or edge of another scene, when a scene
passes 14 nodes or 9 steps, when a box text does not fit, when an icon file is missing or unused, or when the data
holds a 12-digit number, an e-mail address or an ARN with an account. `scripts/tests/test_architecture_page.py` and
`scripts/tests/test_diagrams.py` run `--check` in CI.

## When to update

- A resource added, removed or renamed in `templates/`: the build fails until `stacks.py` describes it.
- A change in `src/auth_bff`, `src/calculator_app/lib`, `scripts/cfn_deploy.py` or the deploy workflows: read the
  changed code and update the captions in `scenes.py`. The build cannot check prose.
- Set `AS_OF` in `build.py` to the date of the change, run the build, open the page in a browser,
  look at the changed scenes (light and dark), then commit the sources and the page together.

## Rules for the data

- Draw only what the code says. Resources of other repositories (API hostname, backends, AppSync, AI API, shared web
  ACL, add-ons artifacts bucket) sit in the grey dashed zone and are described only as far as this repository uses them.
- The Terraform path (`environments/`, `modules/`) is not drawn as stacks: the stacks come from CloudFormation.
- Plain English; at most two or three sentences per step; one idea per step.
- No account ids, e-mail addresses, ARNs with account numbers, domain names or secret values: use `<env>`,
  `<account-id>` and `<page host>` placeholders.
- New icon: `python <diagram-standards skill>/scripts/icons.py path <key> --cloud aws`, copy that file to
  `icons/<key>.svg`. GitHub, the backends and the command-line tool have no official AWS icon: a generic AWS icon is
  used and named in the node detail.
