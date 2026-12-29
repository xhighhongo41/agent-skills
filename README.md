# agent-skills

Personally developed [Agent Skills](https://agentskills.io) for coding agents,
kept in one place so they stay identical across every agent and machine.

日本語の説明は **[README_ja.md](README_ja.md)** をご覧ください。

> **The skills themselves are written in Japanese.** Only this README is in English.
> The author edits these skills regularly and works faster in Japanese, so the skill
> bodies stay in Japanese on purpose. The structure and metadata follow the
> Agent Skills standard, so they load correctly in any supported agent.

## Supported agents

These skills follow the [Agent Skills](https://agentskills.io) open standard and are
tested with:

| Agent | Skill directory |
|---|---|
| [Claude Code](https://code.claude.com) | `~/.claude/skills/` (Windows: `%USERPROFILE%\.claude\skills\`) |
| [OpenAI Codex](https://learn.chatgpt.com/docs/build-skills) | `~/.codex/skills/` (or `$CODEX_HOME/skills/`), where the bundled `skill-installer` installs. Codex's source code marks this location as deprecated but still reads it. Codex also reads `~/.agents/skills/`, a directory OpenCode and Antigravity read too |
| [OpenCode](https://opencode.ai) | `~/.config/opencode/skills/` (same path on Windows) |
| [Google Antigravity](https://antigravity.google) | `~/.gemini/config/skills/` (Windows: `%USERPROFILE%\.gemini\config\skills\`). The Antigravity app, CLI and IDE all read this directory. The skills here are written for the CLI, from Google's documentation, and were tried on CLI 1.6.2 on macOS: installing with `skill-sync`, removing a skill, and the exclusive-run script of `competition` all worked. The app, the IDE and Windows have not been tried. Take `skill-sync` from `variants/antigravity/`, not from `skills/` ([why](#one-name-two-versions)) |

Any other tool that reads the Agent Skills format should work too.

## What's inside

| Skill | Works with | What it does |
|---|---|---|
| `python-coding` | any | Applies a consistent Python style (PEP 8/257/484, type hints, docstrings, single responsibility) when writing or reviewing Python. Tests follow the project's written policy, then the style of its existing tests, and default to pytest when there is neither. Also covers exceptions, standard-library idioms, imports, and configuration and secrets. |
| `test-driven-development` | any | Writes the tests first: signature, tests, a run that confirms they fail, then the implementation. Covers new work, updates and bug fixes, and says what to do when a test itself looks wrong. |
| `japanese-writing` | any | Writes and revises Japanese documents in stages. Structure, content and style are settled before and during drafting; the draft is then polished one spot at a time and checked with a script. Each stage reads a different external skill as reference material (natural-japanese for writing, yomiyasu for polishing), and the skill says what to do where the two disagree. Meant for documents saved to files, or for when you ask for it by name, not for everyday replies. |
| `english-writing` | any | The same for English documents. The agreement on reader, goal, document type and scope, and the writing rules, come from technical-documentation; the finished draft goes through humanizer, which removes the habits typical of AI-written prose. Facts are checked against primary sources before the polish, and nothing the sources do not support is added. The skill's own instructions are in Japanese. |
| `project-start` | any | Sets up a new project: works out whether the directory was cloned or created locally, matches the hosting CLI's active account and the commit identity to the repository owner, lays out the progress document and the untracked notes folder, writes the agent instruction file, picks a license, sets up the ignore rules, and makes the first commit and push. Documents you keep private are ignored through `.git/info/exclude`, so the public `.gitignore` does not reveal that they exist. Every step inspects the current state first, so running it again after completion or an interruption is safe. |
| `version-start` | any | Opens a new version: first checks where the version stands (untouched, already started, already released, a skipped or foreign number), then reads the project docs and the handover document, surveys the codebase, creates the branch, and drafts an implementation plan. Raises only the Critical handovers; asks its questions in plain language, with code names only as a footnote. Resumes a design that was interrupted. Stops before implementing. |
| `version-implement` | any | Drives a fixed plan to completion: an entry gate that checks the version's state, a cycle per task, a decision tree that says when to keep going and when to stop and ask. Sorts the handovers it leaves into Critical / Recommended / Optional. After an interruption it reconciles the record with the commits and resumes from the right task, never discarding uncommitted work. |
| `version-release` | any | Runs the release checklist: an entry gate that refuses a version not yet implemented or already released and resumes an interrupted release from the first unfinished gate, then version-bump detection, a check that everything published *from* the repo (package and container registries, static hosting, manifests fetched by URL) will carry the new version, a look inside any package you build by hand to make sure no private document is in it, doc sync, verification, PR, merge, tag, draft release notes, and a sweep of the handover document that drops what the release made obsolete. |
| `skill-sync` | any (Antigravity has [its own version](#one-name-two-versions)) | Lists which agent on your machine holds which version of each skill, compares against this repository, and updates the ones you pick, writing only inside its own agent's config directory. The comparison covers every file in a skill's folder, scripts and reference documents included. A copy whose version matches but whose content does not is reported as *content differs* and left out of the update by default. A skill that names a target agent is checked against the agent running it, so one meant for somewhere else stays out of the candidates. Remembers, per agent, which skills you want and which you don't, so an unwanted skill is not offered again on every run. Skills registered from other repositories are checked against their origin: an update is reported when the origin's version, the body or any bundled file has changed. When a skill declares external references (material it reads from other authors' repositories), `skill-sync` fetches them at install time and keeps them current. Before it places anything it has fetched, it audits the new and changed files and reports its concerns. |
| `register-external-skill` | any | Brings a skill published in someone else's repository into your agent: clones the repository, lists the skills it carries, flags the ones meant for a different agent, audits what it is about to place and reports its concerns, and patches only the frontmatter when it is missing or inconsistent (the body is never touched). It records where the skill came from under `metadata`, and a checksum list of the skill's other files inside the skill's folder, so `skill-sync` can check all of it for updates later. |
| `remove-skill` | any | Deletes an installed skill from the running agent's own skills directory after showing you what the folder holds: the skill and its bundled files, fetched references, caches and temporary files, and the placement records. It removes the whole folder, confirms that nothing is left, and keeps `skill-sync.json` consistent. Skills that live in another agent's directory, a distribution cache or a plugin's managed area are left alone, with a pointer to the proper way to remove them. |
| `competition` | any | Has several agents build the same thing independently from one start commit and one specification, then takes the best result. The specification and the evaluation criteria are fixed before anyone starts. Entries are checked and ranked from anonymized copies, and any entry that reveals which model, vendor or harness made it is disqualified. The participants then build combined entries from the best parts of the first round, and the best of those is merged into your working branch once you approve. |
| `council` | **OpenCode only** | Runs a round table: several *different* models (none the same as the chair's, preferably from different developers) think about the same question independently. Points they all agree on are settled right away, ending the council early when nothing is left; the rest go through cross-reviews kept in separate files and each participant's answer to the reviews of its own write-up, and the chair (the main session) merges everything into one decision. A participant that loses control is replaced by another model. Each participant keeps one session throughout, and fetched material is shared through a catalogue. The folder for the council's files is kept out of git through `.git/info/exclude`. On OpenCode 2.x, participants can also be started with a model named at launch, when the agent definitions do not supply enough different models or when you name the models yourself. |
| `plugin-update-check` | **OpenCode only** | Checks the npm plugins named in your config and reports which ones have a newer version. On OpenCode 2.x it runs the official `opencode plugin check` and identifies entries pinned to a version from the config, because the command always reports those as current. On 1.x it looks up the latest versions in the registry. Judgement only: it changes nothing. |
| `plugin-update-apply` | **OpenCode only** | Installs the newer version of a plugin. On OpenCode 2.x it runs the official `opencode plugin update`, one plugin at a time. On 1.x it clears the plugin's cache so the next start installs the new version. Asks for explicit approval before changing anything. |

The three `version-*` skills form a workflow (start → implement → release) built around a
`PROJECT.md` progress document. They make no assumption about your language or
stack: everything is discovered from your project's own documents. Handovers between
versions live in one document, tiered as Critical / Recommended / Optional; only the
Critical ones are raised when a version starts, and the progress document keeps a single
short entry per version that each phase updates. If you keep those documents out of
git, each skill checks that git really ignores them before it writes or commits, which
matters on a second machine where the ignore rules are missing. `project-start` sets up
the project those three skills then work in.

`test-driven-development` deliberately stands apart from that workflow. Whether
you work test-first is your policy, not a skill's, so `version-implement` leaves
the implementation style to your global instructions. That means you can write
"we develop test-first" there and leave the procedure itself to this skill.

`japanese-writing` and `english-writing` work in stages, and each stage reads a
skill published by another author as reference material: one for writing, one for
polishing the draft. The two skills here add what the references do not settle when
used together: which one applies at which stage, and what to do when they disagree.
The reference material is not part of this repository. `skill-sync` fetches it from
the authors' repositories when it installs the skill. The **External references**
paragraph under [Updating](#updating) explains how, and
[Acknowledgements](#acknowledgements) lists the four sources.

`competition` is for work that can be done in several ways, where you cannot tell
which way is best without building them. The agent you start it in fixes the
specification and the evaluation criteria, prepares one git worktree slot per
participant, and writes a self-contained brief for them. A participant can be a
subagent of that agent or an agent you start yourself in another harness, and the
participants do not look at each other's work. An entry must not show which model,
vendor or harness made it. An attribution line in a commit message (the line some
harnesses add to name the agent that made the commit) is enough to disqualify an
entry. The skill lists, for Claude Code, Codex, OpenCode and Antigravity, whether
the harness adds such a line and how to keep it out. The agent that evaluates the
entries only counts such traces and does not display them, so it can keep evaluating
without knowing who made what.

You can prepare more slots than you have participants. The competition goes ahead
with the slots that were taken, and an unused slot does not hold it up. Participants
work in parallel, so heavy jobs such as benchmarks can disturb each other's
measurements. For that case the skill includes a script that queues jobs and runs
them one at a time. A participant hands over a job and can stop there: the queue
keeps moving, and a job that exceeds its time limit is stopped. Using the script is
optional. In the second round, starting from the top-ranked entry is the usual
approach, but a participant can build on any other entry. The agent recommends a
winner, and you decide which entry is merged.

If there is an existing implementation to beat, such as your current version or a
well-known tool, name it as the reference. Participants are told what the reference
is, but not how it scores. After the first round the agent measures it the same way
as the entries and reports how far each entry improves on it. If no entry beats it,
you choose what happens next: stop, run the first round again as a new competition
with the reference's results disclosed, or go on to the second round.

Participants can prototype several approaches, including different technology stacks,
before they settle on one. When a participant in the second round borrows a part from
another entry, it measures the result against the entry it started from on every
criterion. If something gets worse, or the expected gain does not appear, it looks for
the cause and reworks the part before deciding to drop it. The agent runs the same
comparison on any improvement it recommends to you. A participant that you start
yourself finishes with a short summary: its entry ID, its slot, the technology it used
and why. Keep the summary to yourself, because it would tell the evaluating agent who
made which entry.

Setting up a competition normally adds no commit to your repository. The slots and
the competition's documents are ignored through `.git/info/exclude`, which applies
only to your own clone. Some tools read `.gitignore` but not that file, and would
process the slots as well. If a tool you depend on does so and no command-line option
keeps it out of them, the agent asks you before it adds a line to `.gitignore`.
Participants follow the brief alone, so they can have a different version of the
skill, or no copy of it.

`council` is one of the three skills that name an agent. All three are for
OpenCode, the other two being `plugin-update-check` and `plugin-update-apply`.
`council` needs subagents backed by
*different* models (different from each other and from the chair, preferably
from different developers) to be worth running, and OpenCode is where you can point
subagents at several providers. Skills like this declare their target in the
`compatibility` field of their frontmatter and say so at the start of their
`description`, so your agent can see what a skill is for before loading it.

### One name, two versions

`skill-sync` exists twice. `skills/skill-sync` is for Claude Code, Codex and OpenCode.
`variants/antigravity/skill-sync` is for Antigravity. They do the same job, but
Antigravity returns at most 46,080 bytes or 800 lines each time it reads a file, and
the common version is longer than that. The Antigravity version has a shorter body
that points to reference files, and it knows Antigravity's own skill directories and
its terminal sandbox.

A skill gets a second version only when one agent needs different content. That
version goes in `variants/<agent>/<skill>/` under the same name, and each version
names its agents in `compatibility`, so every agent matches exactly one of them. The
folder is outside `skills/` because the Claude Code plugin loads everything in
`skills/` and would pick up both.

## Installation

Five routes, all installing the same files. The first two work with any agent;
the other three are each agent's own mechanism.

| Route | For | How updates arrive | Invoked as |
|---|---|---|---|
| **A** Ask your agent | any | re-run the request | `/python-coding` |
| **B** Copy it yourself | any | re-run, or use `skill-sync` | `/python-coding` |
| **C** Codex `skill-installer` | OpenAI Codex | reinstall; it has no version check | `/python-coding` |
| **D** OpenCode `skills` setting | OpenCode | automatic, when a version changes | `/python-coding` |
| **E** Claude Code marketplace | Claude Code | `/plugin marketplace update` | `/agent-skills:python-coding` |

Routes **D** and **E** install every skill at once. **A**, **B** and **C** take one skill at a time.

> **Agent-specific skills and the install routes.** Route **D** reads
> `skills/index.json`, which lists only the skills that work with OpenCode, so
> nothing agent-specific arrives that OpenCode cannot use. Route **E** is a plugin
> and always scans the whole `skills/` folder, so `council` is installed into
> Claude Code too. It is inert there, and you can ignore it. With **A**, **B** and
> **C** you pick each skill yourself; check the **Works with** column first.

> **Two skills need `skill-sync` to finish installing.** `japanese-writing` and
> `english-writing` read reference material that this repository does not contain.
> Whichever route you use, run `skill-sync` afterwards. It fetches the material
> from the authors' repositories. Until then, each of the two skills stops at its
> first step and names what is missing. For details, see **External references**
> under [Updating](#updating).

### Option A — Ask your agent to do it (easiest)

Paste this into your agent, replacing the skill name:

```
Download the `skills/python-coding` folder from
https://github.com/xhighhongo41/agent-skills
and place it in your user skills directory.
```

If your agent doesn't know where its skills live, give it the path from the
**Supported agents** table. On Antigravity, ask for
`variants/antigravity/skill-sync` first and use it to install the rest.

### Option B — Copy it yourself

```bash
git clone https://github.com/xhighhongo41/agent-skills.git
cd agent-skills

# Claude Code
cp -r skills/python-coding ~/.claude/skills/

# OpenAI Codex
cp -r skills/python-coding ~/.codex/skills/

# OpenCode
cp -r skills/python-coding ~/.config/opencode/skills/

# Google Antigravity: install its skill-sync, then let it install the rest
mkdir -p ~/.gemini/config/skills
cp -r variants/antigravity/skill-sync ~/.gemini/config/skills/
```

On Antigravity, run `/skills reload` or start a new conversation, and then run
`/skill-sync`. It lists the skills in this repository and installs the ones you pick.
If the terminal sandbox is on, Antigravity may ask for your approval, because the
sandbox hides the skills directory and blocks the network.

Copy the whole folder, not just `SKILL.md`: each skill ships a small
`agents/openai.yaml` that gives Codex a display name and an example prompt.
Other agents ignore it.

### Option C — Codex `skill-installer`

Codex ships a `skill-installer` skill that can install straight from a GitHub URL:

```
Use skill-installer to install
https://github.com/xhighhongo41/agent-skills/tree/main/skills/python-coding
```

### Option D — OpenCode `skills` setting

OpenCode can fetch skills from this repository itself and keep them current.
Add the manifest directory to the `skills` array in your `opencode.json`:

```json
{
  "skills": ["https://raw.githubusercontent.com/xhighhongo41/agent-skills/main/skills"]
}
```

This form works in OpenCode 1.x and 2.x. Older configurations put the URL in
`{"skills": {"urls": [...]}}`; OpenCode still accepts that object and converts
it to the array form, so an existing setup keeps working.

OpenCode reads `index.json` from that directory, downloads every skill listed in
it, and refetches a skill whenever its version string changes.

To pin a release rather than track the latest, replace `main` in the URL with a
tag such as `v1.0.0`.

### Option E — Claude Code plugin marketplace

```
/plugin marketplace add xhighhongo41/agent-skills
/plugin install agent-skills@xhighhongo41-agent-skills
```

That installs every skill as a single plugin. Two things differ from the other routes:

- **The skills are namespaced.** Invoke them as `/agent-skills:python-coding`,
  not `/python-coding`. If you want the bare name, use Option A or B. A plugin
  copy and a personal copy can coexist without overriding each other.
- **Auto-update is off by default** for third-party marketplaces. Run
  `/plugin marketplace update xhighhongo41-agent-skills` when you want the
  latest, or switch auto-update on under `/plugin` → Marketplaces.

To pin a release, append the tag:
`/plugin marketplace add xhighhongo41/agent-skills@v1.0.0`.

The marketplace is called `xhighhongo41-agent-skills` rather than
`agent-skills` because Claude Code reserves the bare name for official Anthropic
marketplaces.

### Verifying the install

Start a new session and run `/python-coding` (or `/version-start`, and so on).
If you installed through the plugin marketplace (Option E), the name is
`/agent-skills:python-coding`.

Each skill announces itself on first use, for example:

```
python-coding スキル v1.1.1 を使用します
```

That line tells you the skill really loaded and which version you have.

## Recommended: give your agent a role-to-subagent mapping

These skills delegate work to subagents **by role**, never by name: for example
"解析専任サブエージェント" (the analysis specialist) or "読解役サブエージェント"
(the document reader). They have to: a distributed skill cannot know which
subagents exist on your machine.

If you have defined subagents, adding a short mapping to your **global
instructions** removes the guesswork. Put it in the file your agent already reads:

| Agent | Global instructions file |
|---|---|
| Claude Code | `~/.claude/CLAUDE.md` |
| OpenAI Codex | `~/.codex/AGENTS.md` |
| OpenCode | `~/.config/opencode/AGENTS.md` |
| Google Antigravity | `~/.gemini/GEMINI.md` or `~/.gemini/AGENTS.md` |

Something like this is enough:

```markdown
## Subagent roles

When a skill refers to a subagent by role, use these:

- 実装担当サブエージェント (implementation) → <your implementation agent>
- 解析専任サブエージェント (test/lint failure analysis) → <your analysis agent>
- 読解役サブエージェント (reading documents) → <your reader agent>
- 探索役サブエージェント (searching the codebase) → <your search agent>
- Web調査役サブエージェント (web research) → <your research agent>
- 判定役サブエージェント (ruling on whether a test or the implementation is wrong) → <your reviewer agent>
```

This is optional. Without it the agent falls back to whatever general-purpose
subagent it has, which still works, but it picks less precisely.

## If you use both Claude Code and OpenCode

OpenCode reads Claude Code's skill directory natively, so **anything you put in
`~/.claude/skills/` is already visible to OpenCode**. You do not need to install
it twice. To turn that off, set `OPENCODE_DISABLE_CLAUDE_CODE_SKILLS=1`.

If the same skill is in both places, OpenCode keeps only one copy: it merges skills
that share an identifier (the `name` in the frontmatter on 1.x, the name of the
folder that holds `SKILL.md` on 2.x). On 2.x the order is fixed, and the copy in
OpenCode's own config directory wins over the one in `~/.claude/skills/`. On 1.x the
copy read last wins, and the reading order does not appear to be fixed. The note on
compatibility reads (互換読み込み) under the table of known agents in `skill-sync`
has the details.

## Updating

| Route | What to do |
|---|---|
| **A**, **B** | Re-run the install; it overwrites the previous copy |
| **C** | Ask `skill-installer` again. It has no version comparison, so reinstalling *is* the update |
| **D** | Nothing. OpenCode refetches a skill when its version changes |
| **E** | `/plugin marketplace update xhighhongo41-agent-skills` |

To find out what you have, use the `skill-sync` skill from this
repository. It reports the versions you have installed, compares them against
this repository's `index.json`, checks the content of copies whose version
already matches, and, once you approve, fetches and places the copies that
are out of date. You can limit it to a single skill or let it cover
everything.

It also remembers, per agent, which skills you want and which you don't. The
answers live in a small `skill-sync.json` directly under the config directory
of the agent you ran it from (`~/.claude/`, `~/.codex/`, `~/.config/opencode/`;
on Antigravity, inside its skills directory, `~/.gemini/config/skills/`),
never inside the agent's own settings file. An unwanted skill is not offered
for installation again; a wanted skill that is missing is offered explicitly;
one that is installed but marked unwanted is listed, left in place, and not
updated unless you name it. On the first run the current install state is
proposed as the initial values and written once you confirm.

**It writes only inside the config directory of the agent you run it from.** It
will not update another agent's skills on your behalf; to update a different
agent, run `skill-sync` from that agent.

By default `skill-sync` compares your skills against this repository's
`index.json`; on OpenCode it uses the URL from the `skills` setting instead. If
you install from a fork, add a `"source"` entry to `skill-sync.json` with the URL
of the fork's `index.json` or of the directory that holds it. `skill-sync` then
uses that URL ahead of both.

**External references.** A skill can declare, in an `external.json` file in its
folder, material that it reads from other authors' repositories. `japanese-writing`
and `english-writing` each declare two skills; [Acknowledgements](#acknowledgements)
lists them. That material is not in this repository. When `skill-sync` installs or
updates such a skill, it clones each declared repository, takes the part that the
declaration names plus the license files, and places them in `external/` inside
the skill's folder. The reference's own `SKILL.md` is stored as `SKILL.upstream.md`,
so your agent does not load it as a separate skill. On later runs `skill-sync`
checks each source and offers an update when a file it takes has changed. If a
file disappears upstream, your copy of it stays; `skill-sync` reports it and asks
whether to delete it.

Reference updates appear in a section of their own after the list of skills, one
line per reference, whatever the state of the skill that declares it. You can pick a
reference on its own, or name it as an argument, in the form `<skill>/<reference>`
(for example `japanese-writing/yomiyasu`). That updates only the reference and does
not refetch the skill.

References can be placed only in a copy that lives in the agent's own skills
directory. A copy installed through OpenCode's `skills` setting (route **D**) or the
Claude Code marketplace (route **E**) sits in an area that `skill-sync` does not
write to. For such a copy, `skill-sync` offers to install a second copy into your
own skills directory, and that copy receives the references.

**An audit before anything is placed.** Skills and references written by other
people can contain instructions or scripts that cause harm, or scripts that cannot
run on your machine. Before `skill-sync` places fetched content, it reads the
files that are new or that differ from your copy, and it reports its findings
along with the list it asks you to approve. This applies to skills from this
repository, skills from other repositories and references alike. Each finding
falls into one of three classes: suspected harm, unlikely to work in this
environment, or worth knowing before you decide. The audit only reads. It never
runs what it examines and does not follow instructions it finds there. By default
`skill-sync` skips a target with a suspected-harm finding, and answering "all of
them" does not select it; to place it, name it. `register-external-skill` runs the same
audit. The audit is a static reading and does not guarantee that the content is
safe.

**Upgrading from a release before 3.0.0.** A `skill-sync` older than 2.0.0 does
not fetch references. Update `skill-sync` first, restart your agent so that it
loads the new version, and then run `skill-sync` again. The second run fetches
the references.

**Skills from other repositories.** `register-external-skill` installs a skill published
elsewhere into the running agent's own skills directory. It records the origin
(repository, path, ref, commit and a digest of the `SKILL.md` body) under `metadata` in
the skill's frontmatter, and a checksum list of the skill's other files in a
`.skill-sync/` folder inside the skill. `skill-sync` then checks those skills too: it
fetches the origin, compares the body and the other files with what was recorded and
with your copy, and reports *up to date*, *update available* or *content differs* (your
copy was edited, or both sides changed). `remove-skill` deletes a skill's whole folder
from that directory after confirmation, fetched references included.

## Versioning

Each skill carries its own version in its frontmatter, independent of this
repository's release tags:

```yaml
metadata:
  version: "1.0.0"
```

Versions follow semantic versioning: a breaking change to a procedure bumps the
major, a new step bumps the minor, wording fixes bump the patch.

The repository itself is versioned separately, in the top-level `VERSION` file
and in the release tags. That is the number the Claude Code plugin reports.

**The repository version bumps whenever any skill changes, even one**, and
it follows the largest change in the release: a skill's major bump makes it a
major release, a minor a minor, patches a patch. Plugin users only see an update
when this number moves, so it moves whenever a skill does.
CI enforces this: a change under `skills/` or `variants/` with no matching version
bump fails the build.

## Changelog

| Version | What changed |
|---|---|
| **4.3.0** | Keeps private documents out of git without revealing that they exist. Until now `project-start` listed the progress document, the notes folder and the agent instruction file in `.gitignore`, which is public and so gave their names away. `project-start` 1.4.0 puts them in `.git/info/exclude`, which stays in your own clone, and leaves only lines such as build output in `.gitignore`. If your project already lists them in `.gitignore`, nothing breaks. The next time you run `project-start`, it asks once whether to keep those lines or move them, and records your answer. Moving them does not remove the names from past commits. It also means that every other clone needs the same lines in its own `.git/info/exclude` before it pulls the change; otherwise the documents show up there as untracked files. Some packaging tools do not read `.git/info/exclude`: `npm pack` and hatchling's source distributions included the private documents, contents and all, when we tried them. `project-start` therefore suggests listing the files that belong in the package, and `version-release` 1.7.0 looks inside a package you build by hand before you publish it. `version-start` 1.8.0, `version-implement` 1.6.0 and `version-release` check that private documents are ignored before they write or commit, and add the missing lines. `council` 1.6.0 does the same for its own folder. |
| 4.2.0 | Lets `competition` measure entries against an existing implementation, and checks that combining entries does not make them worse. No other skill has changed. In `competition` 1.3.0 you can name a reference, such as your current version or a well-known tool. The agent measures it after the first round, together with the entries, and reports how far each entry improves on it. If no entry beats the reference, you choose whether to stop, to run the first round again as a new competition with the reference's results disclosed, or to go on to the second round. The brief now says that participants can prototype several approaches and technology stacks before they settle on one. A participant that you start yourself finishes with a short summary of its entry ID, its slot, the technology it used and why. One that the evaluating agent starts reports only that it has finished, and puts the technology and the reasons in its notes, so the evaluation stays anonymous. Participants in the second round measure each combined entry against the entry it started from, and record what they expected, what they measured and what they dropped. The agent does the same for any improvement it recommends, before it asks for your decision. A competition started with an earlier version can be continued, and runs without a reference. |
| 4.1.0 | Changes how `competition` keeps its files out of git, and prepares it for participants with different versions of the skill. No other skill has changed. `competition` 1.2.0 ignores the slots and the competition's documents through `.git/info/exclude`, where 1.1.0 added a line to `.gitignore` and committed it. The new way needs no commit and leaves no trace of the competition in the repository's history. The agent still proposes `.gitignore`, and asks first, when a tool you depend on reads only that file (Black and Prettier do) and no command-line option keeps it out of the slots, or when you want the setting in every clone. If your project already has the `.gitignore` line, you can leave it as it is. A project that publishes its working documents can leave the competition's documents visible to git and commit them, with your approval, after the winner is decided. The brief now tells participants to follow it alone, even if they have the skill installed. The agent that runs the competition records the version it uses, and tells you if a later session continues with a different one. |
| 4.0.0 | Adds support for Google Antigravity. Every skill except the three for OpenCode can be used there. `skill-sync` 2.3.0 now comes in two versions with the same name. The one in `variants/antigravity/` is for Antigravity: its body fits in a single file read, and it handles Antigravity's skill directories, the order in which they take precedence, and the terminal sandbox. The one in `skills/` is for Claude Code, Codex and OpenCode, and only its version and its list of supported agents have changed. If you copied that one into Antigravity by hand, replace it with the Antigravity version. `competition` 1.1.0 can prepare more slots than there are participants and goes ahead with the ones that were taken. It includes an optional script that runs heavy jobs one at a time, so that parallel participants do not disturb each other's measurements. The script supports macOS, Linux and Windows. On Windows, automated tests cover the script itself, but nobody has yet run it there from an agent. Participants in the second round can build on any entry, not only the top-ranked one, and you make the final choice. `register-external-skill` and `remove-skill` 1.4.0 know Antigravity's directories, and `project-start` 1.3.0 knows its instruction files. |
| 3.3.0 | Updates `english-writing` and `japanese-writing` for new versions of the references they read: humanizer 5.0.2 (was 4.0.0) and yomiyasu 3.6.0 (was 3.1.0). No skill is added, and the other thirteen are unchanged. Version 5 of humanizer changed its layout, so `english-writing` 1.2.0 names the parts of 5.0.2 that it reads to polish a draft. After you update `english-writing`, update its humanizer reference too, because 1.2.0 cannot find those parts in humanizer 4.0.0. `skill-sync` lists reference updates in a section of their own, and takes `english-writing/humanizer` as an argument to update that reference alone. Version 1.2.0 also settles more cases where its two references disagree. During the polish it adds a calculation or an example only when the sources support it, and it keeps the grammatical person a technical document already uses. It returns the final text, and it explains its changes only when you ask. When you ask for a review only, it points to the passages worth changing and leaves the file untouched. `japanese-writing` 1.1.2 records yomiyasu 3.6.0 as the version it was checked against. Its procedure is unchanged and works with yomiyasu 3.1.0 or 3.6.0, so updating yomiyasu is optional. Both skills now say that a reference older than the checked version might not match their instructions until `skill-sync` updates it. |
| 3.2.0 | Adds `competition` and brings `council` and both `plugin-update` skills to OpenCode 2.x. `competition` 1.0.0 has several agents build the same thing independently from one start commit and one specification, ranks the entries from anonymized copies, and merges the best combined entry into your working branch once you approve. Participants can run in other harnesses, and an entry that shows who made it, through an attribution line for example, is disqualified. `plugin-update-check` and `plugin-update-apply` 1.2.0 tell OpenCode 1.x and 2.x apart: on 2.x they use `opencode plugin check` and `opencode plugin update`, and on 1.x they keep the registry lookup and the cache removal. `council` 1.5.0 works on 2.x, where participants run in parallel and can be started with a model named at launch. `skill-sync` 2.2.0 lists reference updates in a section of their own and can update one reference alone as `<skill>/<reference>`. It also compares your files with the SHA-256 digests that `skills/index.json` now records for every file, fetches only the files that differ, and reads both layouts of OpenCode's skill cache. `register-external-skill` and `remove-skill` 1.3.0 carry the same corrected OpenCode and Codex facts. `japanese-writing` and `english-writing` 1.1.1 say what to do when `skill-sync` reports the references as current but their layout still does not match. The three version-management skills, `project-start` and `test-driven-development` close gaps, mostly in resuming after an interruption, recording which account to use, and what to do after a merge. Fifteen skills in all. |
| 3.1.0 | All fourteen skills are revised, and none is added. `skill-sync` 2.1.0 also scans `~/.agents/skills/`, which the current Codex documentation names as the user skills directory and which OpenCode reads too; it keeps writing to `~/.codex/skills/`, which Codex still reads. It reads OpenCode's `skills` array as well as the older `skills.urls` object, takes the distribution source from a `"source"` entry in `skill-sync.json` when you install from a fork, and holds back a reference whose upstream changed shape and tells you why. `japanese-writing` and `english-writing` 1.1.0 stop and ask when a reference no longer matches what they expect. `python-coding` 1.2.0 puts its safety rules above project conventions and adds a docstring style section (Google style unless the project says otherwise). `test-driven-development` 1.1.0 changes a test only when two independent judges both find the test at fault, and requires a test added after the implementation to fail against a deliberately broken implementation first. The three version-management skills, `council`, `project-start` and both `plugin-update` skills close gaps found when their text was revised for 3.0.0, mostly in resuming after an interruption, switching accounts, and what to report. |
| 3.0.0 | Two new skills for writing documents, and a `skill-sync` that fetches what they need. `japanese-writing` and `english-writing` write and revise documents in stages, reading skills published by other authors as reference material: natural-japanese and yomiyasu for Japanese, technical-documentation and humanizer for English. That material is not shipped here. A skill declares it in `external.json`, and `skill-sync` 2.0.0 fetches the declared files from the authors' repositories at install time, keeps them in `external/` inside the skill's folder, and tracks them for updates. `skill-sync` 2.0.0 also compares every file of a skill registered from another repository, where it used to compare only the `SKILL.md` body, and it audits new and changed files before placing them: it reads without running anything, sorts its findings into suspected harm, unlikely to work here, and worth knowing, and skips a target with a suspected-harm finding unless you name it. `register-external-skill` 1.1.0 runs the same audit and records a checksum list of the skill's files. `remove-skill` 1.1.0 shows what a skill's folder holds and deletes all of it, fetched references included. The text of every skill was revised with `japanese-writing` to read more plainly, without changing what any rule means; nine skills get a patch version for it. If you are upgrading, update `skill-sync` first, restart your agent, and run it again so that the references are fetched. Fourteen skills in all. |
| 2.1.0 | `council` 1.3.0 wastes less time and keeps opinions independent. After the first stage the chair settles every point all participants agree on, merging the best details of each write-up, and stops there when nothing is left to debate; a point it doubts can still go to review. Cross-reviews are now one file per write-up and reviewer, so no reviewer reads another's review. Participants are picked to differ from the chair's model and, where possible, from each other's developer, and one that loses control or breaks the rules is replaced by a different model. All files of one council (write-ups, reviews, agreed points, the final decision and the shared material) now live in one folder per topic. The continuation table covers both OpenCode 1.x (`task` / `task_id`) and 2.x (`subagent` / `sessionID`). |
| 2.0.0 | Three new skills. `project-start` sets up a new project end to end (whether the directory was cloned or created locally, the hosting CLI's account and the commit identity matched to the repository owner, the progress document and notes folder, the agent instruction file, license, `.gitignore`, first commit and push) and can be re-run safely because every step inspects the current state first. `register-external-skill` brings a skill from someone else's repository into the running agent, patching only the frontmatter and recording the origin under `metadata`; `remove-skill` deletes a skill after confirmation and keeps `skill-sync.json` consistent. `skill-sync` 1.5.0 checks registered external skills against their origin (by version when there is one, by a digest of the body when there is not), with an origin column in the listing and the eight states unchanged. The three version skills now sort handovers into Critical / Recommended / Optional, keep them in one handover document, raise only the Critical ones when a version starts, and keep a single short entry per version in the progress document instead of appending one per phase. Twelve skills in all. |
| 1.9.0 | `skill-sync` now remembers, per agent, which skills you want and which you don't. The answers live in a small `skill-sync.json` directly under the config directory of the agent that ran it, never inside the agent's own settings file, so an unwanted skill stops being offered on every run. A wanted skill that is not installed is offered explicitly; one that is installed but marked unwanted is listed, left in place and not updated unless you name it. On the first run the current install state is proposed as the initial values and written once you confirm; a skill the file does not know about is asked about the same way; an unreadable file is reported and never overwritten. The eight states are unchanged; the setting is shown as a column. |
| 1.8.0 | `python-coding` gains a section on writing tests. The style is decided in a fixed order (the project's written policy first, then the style of its existing tests, and pytest only when there is neither), so a new test never introduces a second framework into a suite. When pytest is the answer, ten rules cover discovery names, layout, bare `assert`, `pytest.raises`, `parametrize`, fixtures, `conftest.py`, isolation and skips; whether to write tests first is left to you. Seven standing guidelines are added (type hints matched to the project's Python version, exceptions, standard-library idioms, module layout and imports, using the project's own tooling, configuration and secrets, and typed data structures), and the skill now opens with a priority rule: the project's written conventions win, then its existing code, then the skill's defaults. |
| 1.7.0 | `council` now keeps each participant's subagent session alive through all three stages: the cross-review and the answer stage are follow-up prompts to the session that wrote the original write-up, so what it read and why it decided stays in context. When a session cannot be continued, a fresh instance of the same participant is started and reads its own write-up to catch up. Material fetched during a council (abstracts, papers, manuals) now goes into a per-topic folder with a catalogue of what each file is and where it came from; participants check the catalogue before searching, so the same source is not downloaded three times. `skill-sync` now compares content as well as versions: a copy whose version matches the distribution but whose files do not is reported as *content differs*, with the file names and the size of the difference, and is left out of the update until you confirm it one by one. |
| 1.6.0 | The three version-management skills now check where a version stands before doing anything. `version-start`, `version-implement` and `version-release` read the same seven-state model (untouched, being designed, designed, being implemented, implemented, being released, released) from the branches, tags, plan, record and progress document, print a summary, and go ahead without asking when the state is the one they expect. They ask only when something is off: a version that skips over a lower one still unreleased, a number that belongs to no version of this project, a version already started or already released. Each skill also resumes its own interrupted run: `version-start` finishes a half-written plan without recreating the branch, `version-implement` reconciles the record with the commits on the branch and continues from the right task without discarding uncommitted work, and `version-release` picks up from the first gate whose trace (PR, merge, tag, release notes, progress entry) is missing, never redoing a finished one. Questions from all three are phrased in plain language, with file and branch names only as a footnote. |
| 1.5.0 | `council` now runs in three stages instead of two. After the round of cross-reviews, each participant reads the reviews left on its own write-up and answers them (what it accepts, what it rebuts, and what it learned), so everyone gets to see the reactions to its own idea, which the two-stage flow only offered to whoever happened to be launched last. Reviewers now judge the original write-up alone, and the files follow a fixed section layout so the answers land in the right place. `version-release` gains a gate that looks for everything published *from* the repository (package and container registries, static hosting, manifests fetched by URL, docs sites) and checks that each will carry the new version, fixing what it can and listing the rest as work left for you. `version-start` now phrases its questions in plain language, with code names only as a footnote, so you can answer without reading the code. |
| 1.4.0 | `skill-sync` now reads each skill's `compatibility`, so one written for a different agent is kept out of the update and install candidates instead of being offered silently. It also scans the cache that remotely distributed skills land in, a place it never looked before, where an old copy can sit unnoticed. `skills/index.json` now carries `compatibility` for the skills that declare one, and the manifest is cross-checked against the skill's own frontmatter before anything is written, so a stale manifest cannot smuggle in a skill for the wrong agent. Adds two OpenCode-only skills for npm plugin updates (`plugin-update-check` reports what is out of date, `plugin-update-apply` clears the cache after asking), bringing the collection to nine. `version-start` now settles options-shaped questions in conversation and leaves only what genuinely needs a written answer in the plan. |
| 1.3.0 | Adds `council`, an OpenCode-only skill that runs a round table: several different models write up the same question independently, review each other, and the main session merges the result into one decision. This is the first skill in the repository written for one agent, so agent-specific skills now declare their target in `compatibility`, CI checks that the declaration and the `description` agree, and `skills/index.json`, the manifest OpenCode installs from, carries only the skills that list OpenCode. |
| 1.2.0 | Adds the `test-driven-development` skill: signature, tests, a run that confirms they fail, then the implementation, covering new work, updates and bug fixes. Each way of making a test pass without meaning it lists how to spot it, since naming the rule alone does not stop it. Also corrects the `version-implement` entry in the skill table, which promised TDD cycles the skill never mandated. |
| 1.1.0 | `skill-sync` now writes only inside the config directory of the agent running it, and will not update another agent's skills on your behalf; run it from that agent instead. The three version-workflow skills handle a hosting CLI holding several accounts: they switch to the repository's owner when needed and always switch back. |
| 1.0.0 | Install manifests for the official routes (OpenCode's `skills.urls` and the Claude Code plugin marketplace), both verified on real installs, alongside the existing Codex `skill-installer` route. Adds the `skill-sync` skill, which reports what is installed where and updates what you pick. |
| 0.1.0 | First collection: four skills gathered into one repository with unified conventions, versions and CI validation. Pre-release; manual copy only. |

Each release's full notes are on the
[releases page](https://github.com/xhighhongo41/agent-skills/releases).

## Acknowledgements

`japanese-writing` and `english-writing` rely on four skills written and published by
other people. This repository contains none of their content. `skill-sync` fetches
the parts each skill uses from the author's repository at install time, together
with the license files.

| Skill | Author | Repository | License |
|---|---|---|---|
| natural-japanese | coji | [coji/natural-japanese](https://github.com/coji/natural-japanese) | MIT |
| yomiyasu | nanaism | [nanaism/yomiyasu](https://github.com/nanaism/yomiyasu) | MIT (its emoji table: Unicode License V3) |
| technical-documentation | dsebastien | [dsebastien/technical-documentation-skill](https://github.com/dsebastien/technical-documentation-skill) | Apache-2.0 |
| humanizer | Siqi Chen (blader) | [blader/humanizer](https://github.com/blader/humanizer) | MIT |

Thank you to the authors for publishing these skills.

## License

[MIT](LICENSE)
