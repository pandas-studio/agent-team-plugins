"""dev-trio's repo-fact.sh: fixed gh/git queries with operands that cannot change them."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import git_isolation
import process_group

PLUGIN = Path(__file__).resolve().parents[1] / 'dev-trio'
SCRIPT = PLUGIN / 'bin/repo-fact.sh'
ABSENT = '0123456789abcdef0123456789abcdef01234567'
MARKER = '(repo-fact: '
PR_FIELDS = 'number,url,title,state,body,baseRefName,baseRefOid,headRefName,headRefOid'


class RepoFactTests(unittest.TestCase):
    def setUp(self):
        git_isolation.isolate(self)
        temporary = tempfile.TemporaryDirectory(prefix='repo fact ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.tools = self.root / 'tools'
        self.tools.mkdir()
        self.gh_log, self.git_log = self.root / 'gh.jsonl', self.root / 'git.log'
        gh = self.tools / 'gh'
        gh.write_text(
            f'#!{sys.executable}\n'
            'import json, os, sys\n'
            "with open(os.environ['GH_LOG'], 'a') as f:\n"
            '    f.write(json.dumps([sys.argv[1:], sys.stdin.read()]) + "\\n")\n'
            "sys.stdout.write('gh output\\n')\n"
            "sys.stderr.write(os.environ.get('GH_STDERR', ''))\n"
            "sys.exit(int(os.environ.get('GH_RC', '0')))\n")
        gh.chmod(0o755)
        self.git_shim()
        self.env = {k: v for k, v in os.environ.items() if k not in ('BASH_ENV', 'ENV', 'DEV_TRIO_GH_CLI')}
        self.env.update(PATH=f"{self.tools}:{self.env['PATH']}", GH_LOG=str(self.gh_log))
        # The script's locale, so that the reference output of self.git matches its git's.
        self.enter(mock.patch.dict(os.environ, LC_ALL='C'))
        self.repo = self.root / 'repo'

    def enter(self, context):   # TestCase.enterContext needs Python 3.11
        context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)

    def git_shim(self, body=''):
        """The git that repo-fact.sh finds: logs its arguments, runs BODY, then the real one."""
        shim = self.tools / 'git'
        shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{self.git_log}"\n{body}\n'
                        f'exec {shutil.which("git")} "$@"\n')
        shim.chmod(0o755)

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def init(self, path, *options):
        path.mkdir()
        self.git('init', '-q', *options, cwd=path)
        self.git('config', 'user.email', 'test@example.com', cwd=path)
        self.git('config', 'user.name', 'Test User', cwd=path)

    def commit(self, message, files, cwd=None):
        cwd = cwd or self.repo
        for name, content in files.items():
            (cwd / name).parent.mkdir(parents=True, exist_ok=True)
            (cwd / name).write_text(content)
        self.git('add', '-A', cwd=cwd)
        self.git('commit', '-q', '-m', message, cwd=cwd)
        return self.git('rev-parse', 'HEAD', cwd=cwd)

    def history(self, *options):
        """Three commits: START, then PLAIN and ODD, which change files whose names differ
        only in how a pathspec or a revision parser would read them."""
        self.init(self.repo, *(options or ('--object-format=sha1',)))
        plain = ['b', 'x', 'a', 'same', 'sub/same', 'sub/b']
        self.odd = [':(top)b', '-x', 'a;b', 'x..HEAD', '*', 'é']
        self.start = self.commit('START', {name: f'start {name}\n' for name in plain + self.odd})
        self.plain = self.commit('PLAIN', {name: f'plain {name}\n' for name in plain})
        self.last = self.commit('ODD', {name: f'odd {name}\n' for name in self.odd})

    def fact(self, *args, cwd=None, stdin='', **env):
        self.gh_log.write_text('')
        self.git_log.write_text('')
        return process_group.run([str(SCRIPT), *args], cwd=cwd or self.repo, env=self.env | env,
                                 input=stdin, capture_output=True, text=True, timeout=30)

    def gh_calls(self):
        return [json.loads(line) for line in self.gh_log.read_text().splitlines()]

    def final_git_calls(self):
        return [line for line in self.git_log.read_text().splitlines()
                if re.search(r'(^| )(log|show|blob)( |$)', line)]

    def assert_stopped(self, result, line):
        self.assertEqual((result.returncode, result.stdout), (2, ''), result.stderr)
        self.assertEqual(result.stderr.splitlines()[-1], f'(repo-fact: {line})')
        self.assertEqual(self.gh_calls(), [])
        self.assertEqual(self.final_git_calls(), [])

    def test_each_gh_form_runs_its_one_command(self):
        self.root.joinpath('repo').mkdir()
        for args, argv in {
            ('pr', '55'): ['pr', 'view', '55', '--json', PR_FIELDS],
            ('pr-comments', '55'): ['pr', 'view', '55', '--comments'],
            ('pr-diff', '55'): ['pr', 'diff', '55'],
            ('pr-checks', '123456789'): ['pr', 'checks', '123456789'],
            ('issue', '9'): ['issue', 'view', '9', '--json', 'number,url,title,state,body'],
            ('issue-comments', '9'): ['issue', 'view', '9', '--comments'],
            ('run', '51506500548'): ['run', 'view', '51506500548'],
            ('run-log-failed', '51506500548'): ['run', 'view', '51506500548', '--log-failed'],
        }.items():
            with self.subTest(form=args[0]):
                result = self.fact(*args, stdin='not for gh\n')
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, 'gh output\n', ''))
                self.assertEqual(self.gh_calls(), [[argv, '']])

    def test_the_commands_status_and_output_are_passed_on(self):
        self.repo.mkdir()
        # 2 too: without the marker line it is gh's own.
        for status in (1, 2, 8):
            with self.subTest(status=status):
                result = self.fact('pr-checks', '55', GH_RC=str(status), GH_STDERR='some checks\n')
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (status, 'gh output\n', 'some checks\n'))

    def test_the_gh_binary_can_be_named_and_its_absence_is_a_refusal(self):
        self.repo.mkdir()
        self.assert_stopped(self.fact('pr', '55', DEV_TRIO_GH_CLI=str(self.root / 'no gh')),
                            'refused: gh not found')
        other = self.root / 'other gh'
        shutil.copy(self.tools / 'gh', other)
        (self.tools / 'gh').write_text('#!/bin/sh\nexit 99\n')
        self.assertEqual(self.fact('pr', '55', DEV_TRIO_GH_CLI=str(other)).returncode, 0)

    def test_malformed_values_run_nothing(self):
        self.history()
        c = self.last
        number, commit = 'refused: not a number of the expected form', 'refused: not a commit ID'
        touch = self.root / 'touched'
        for args, line in {
            (): 'refused: unknown form; see repo-fact.sh --help',
            ('api', 'x'): 'refused: unknown form; see repo-fact.sh --help',
            ('pr',): 'refused: wrong number of values for pr',
            ('pr', '55', '--web'): 'refused: wrong number of values for pr',
            ('file', c): 'refused: wrong number of values for file',
            ('log',): 'refused: wrong number of values for log',
            ('show', c, 'b', 'x'): 'refused: wrong number of values for show',
            ('pr', ''): number,
            ('pr', f'55; touch {touch}'): number,
            ('pr', f'$(touch {touch})'): number,
            ('pr', '--web'): number,
            ('pr', '#55'): number,
            ('pr', '055'): number,
            ('pr', '0'): number,
            ('pr', '55\n56'): number,
            ('pr', '٥٥'): number,
            ('issue', '1234567890'): 'refused: number too long',
            ('run', '1' * 21): 'refused: number too long',
            ('show', ''): commit,
            ('show', '-c'): commit,
            ('show', f'--output={touch}'): commit,
            ('show', 'main'): commit,
            ('show', 'HEAD~1'): commit,
            ('show', c.upper().replace('0', 'A')): commit,
            ('show', c + '\n'): commit,
            ('show', c[:6]): 'refused: a commit ID has 7 to 64 digits',
            ('show', 'a' * 65): 'refused: a commit ID has 7 to 64 digits',
            ('log', c): 'refused: log needs a range A..B',
            ('log', f'{self.start}...{c}'): commit,
            ('log', f'..{c}'): commit,
            ('log', f'{c}..'): commit,
            ('log', f'{self.start}..{c}..{c}'): commit,
            ('log', f'--output={touch}..{c}'): commit,
            ('show', c, ''): 'refused: empty path',
            ('log', f'{self.start}..{c}', ''): 'refused: empty path',
            ('file', c, ''): 'refused: empty path',
            ('file', c, 'b\nx'): 'refused: control character in the path',
            ('show', c, 'b\x1b[2J'): 'refused: control character in the path',
        }.items():
            with self.subTest(args=args):
                self.assert_stopped(self.fact(*args), line)
                self.assertEqual(self.git_log.read_text(), '')   # not even a probe
        self.assertFalse(touch.exists())

    def check_git_forms(self):
        """The three git forms on self.history(); the paths are checked by what comes back."""
        span = f'{self.start}..{self.last}'
        result = self.fact('log', span)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout, self.git('log', '--stat', span) + '\n')
        for commit in (self.last, self.last[:7]):
            result = self.fact('show', commit)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            self.assertEqual(result.stdout, self.git('show', '--stat', '--patch', self.last) + '\n')
        self.assertEqual(self.fact('log', f'{self.plain[:7]}..{self.last[:7]}').stdout,
                         self.git('log', '--stat', f'{self.plain}..{self.last}') + '\n')
        for name in self.odd:
            with self.subTest(path=name):
                # ODD changed this file alone; PLAIN changed what its name would select.
                log = self.fact('log', span, name).stdout
                self.assertIn('ODD', log)
                self.assertNotIn('PLAIN', log)
                self.assertIn('1 file changed', log)
                show = self.fact('show', self.last, name).stdout
                self.assertIn(f'+odd {name}\n', show)
                self.assertEqual(show.count('\n+odd '), 1)
                self.assertEqual(self.fact('show', self.plain, name).stdout, '')
                self.assertEqual(self.fact('file', self.last, name).stdout, f'odd {name}\n')
                self.assertEqual(self.fact('file', self.start, name).stdout, f'start {name}\n')

    def test_git_forms(self):
        self.history()
        self.check_git_forms()

    def test_git_forms_in_a_sha256_repository(self):
        probe = subprocess.run(['git', 'init', '-q', '--object-format=sha256', str(self.root / 'probe')],
                               capture_output=True)
        if probe.returncode:
            self.skipTest('this git has no SHA-256 repositories')
        self.history('--object-format=sha256')
        self.assertEqual(len(self.last), 64)
        self.check_git_forms()
        self.assert_stopped(self.fact('show', ABSENT), f'commit not found: {ABSENT}')

    def test_paths_from_a_subdirectory(self):
        self.history()
        sub = self.repo / 'sub'
        self.assertIn('+plain sub/same\n', self.fact('show', self.plain, 'same', cwd=sub).stdout)
        self.assertIn('+plain same\n', self.fact('show', self.plain, '../same', cwd=sub).stdout)
        self.assertIn('sub/same', self.fact('log', f'{self.start}..{self.last}', 'same', cwd=sub).stdout)
        self.assertEqual(self.fact('file', self.last, 'same', cwd=sub).stdout, 'plain same\n')
        self.assertEqual(self.fact('file', self.last, './same', cwd=sub).stdout, 'plain sub/same\n')
        # Literal here too: at the root ODD changed `:(top)b`, and `b` was changed by PLAIN.
        self.assertEqual(self.fact('log', f'{self.start}..{self.last}', ':(top)b', cwd=sub).stdout, '')

    def test_a_path_that_is_no_file(self):
        self.history()
        for path in ('sub', 'nope'):
            with self.subTest(path=path):
                result = self.fact('file', self.last, path)
                self.assertEqual((result.returncode, result.stdout), (128, ''))
                self.assertNotIn(MARKER, result.stderr)
        self.assertIn('sub/same', self.fact('show', self.plain, 'sub').stdout)
        result = self.fact('show', self.plain, 'nope')
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, '', ''))

    def test_only_a_commit_id_is_a_commit(self):
        self.history()
        self.git('branch', 'deadbeef', self.start)
        self.git('branch', self.plain[:8], self.start)
        self.git('tag', '-a', '-m', 'tagged', 'v1', self.last)
        self.assert_stopped(self.fact('show', 'deadbeef'), 'commit not found: deadbeef')
        self.assert_stopped(self.fact('show', ABSENT), f'commit not found: {ABSENT}')
        self.assert_stopped(self.fact('log', f'{self.start}..{ABSENT}'), f'commit not found: {ABSENT}')
        self.assert_stopped(self.fact('log', f'{ABSENT}..{self.start}'), f'commit not found: {ABSENT}')
        self.assertIn('PLAIN', self.fact('show', self.plain[:8]).stdout)
        # Git finds the commit for these too: it ignores what follows a full ID.
        for extra in ('f', '00', 'f' * 24):
            with self.subTest(extra=extra):
                self.assert_stopped(self.fact('show', self.last + extra), f'commit not found: {self.last}{extra}')
        for name, kind in (('HEAD:b', 'blob'), ('HEAD^{tree}', 'tree'), ('v1', 'tag')):
            with self.subTest(kind=kind):
                oid = self.git('rev-parse', name)
                self.assert_stopped(self.fact('show', oid), f'refused: the ID names a {kind}, not a commit')

    def test_an_ambiguous_id_is_refused(self):
        self.history()
        # Two objects on one seven-digit prefix are not found by chance, so git answers so.
        self.git_shim(f'case "$*" in *--disambiguate=*) printf "%s\\n" {self.last} {self.start}; exit 0 ;; esac')
        self.assert_stopped(self.fact('show', self.last[:7]), 'refused: ambiguous commit ID')

    def test_a_git_that_fails_is_not_a_missing_commit(self):
        self.history()
        for match in ('--get-regexp', '--disambiguate=', 'cat-file -t'):
            with self.subTest(fails=match):
                # Without a newline: the marker still gets a line of its own.
                self.git_shim(f'case "$*" in *"{match}"*) printf "fatal: no" >&2; exit 128 ;; esac')
                self.assert_stopped(self.fact('show', self.last), 'refused: git failed')
        self.git_shim()
        outside = self.root / 'outside'
        outside.mkdir()
        self.assert_stopped(self.fact('show', self.last, cwd=outside, GIT_CEILING_DIRECTORIES=str(self.root)),
                            'refused: git failed')

    def partial_clone(self):
        """A blob:none clone without a checkout: its commits are there, their blobs are not."""
        self.history()
        self.git('config', 'uploadpack.allowFilter', 'true')
        self.git('config', 'uploadpack.allowAnySHA1InWant', 'true')
        clone = self.root / 'partial'
        subprocess.run(['git', 'clone', '-q', '--no-checkout', '--filter=blob:none', f'file://{self.repo}',
                        str(clone)], check=True, capture_output=True)
        return clone

    def missing_objects(self, clone):
        listed = self.git('rev-list', '--objects', '--missing=print', self.last, cwd=clone)
        return sorted(line for line in listed.splitlines() if line.startswith('?'))

    def test_a_partial_clone_is_never_fetched_into(self):
        if subprocess.run(['git', '--no-lazy-fetch', 'version'], capture_output=True).returncode:
            self.skipTest('this git has no --no-lazy-fetch')
        clone = self.partial_clone()
        self.git('cat-file', 'blob', f'{self.last}:x', cwd=clone)   # fetches this one file
        missing = self.missing_objects(clone)
        self.assertTrue(missing)
        trace = self.root / 'trace'

        def traced(*args):
            trace.write_text('')
            result = self.fact(*args, cwd=clone, GIT_TRACE=str(trace))
            self.assertEqual(len(self.final_git_calls()), 1)
            ran = [line for line in trace.read_text().splitlines() if ' git ' in line]
            self.assertTrue(ran)
            self.assertEqual([line for line in ran if re.search(r'\bgit\b.*\sfetch(\s|$)', line)], [])
            self.assertEqual(self.missing_objects(clone), missing)
            return result

        self.assertEqual(traced('file', self.last, 'x').stdout, 'plain x\n')
        for args in (('file', self.last, 'b'), ('show', self.last), ('log', f'{self.start}..{self.last}')):
            with self.subTest(form=args[0]):
                result = traced(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn(MARKER, result.stderr)

    def test_an_older_git_is_refused_in_a_partial_clone_only(self):
        clone = self.partial_clone()
        missing = self.missing_objects(clone)
        # GIT_NO_LAZY_FETCH came with the option, so an older git ignores it as well.
        self.git_shim('unset GIT_NO_LAZY_FETCH\ncase " $* " in *" --no-lazy-fetch "*) '
                      'echo "unknown option: --no-lazy-fetch" >&2; exit 129 ;; esac')
        old = 'refused: a partial clone needs Git 2.45.0 or newer'
        for keys in ('all', 'filter only'):
            if keys == 'filter only':   # git still fetches what is missing
                self.git('config', '--unset', 'remote.origin.promisor', cwd=clone)
            for args in (('file', self.last, 'b'), ('show', self.last), ('log', f'{self.start}..{self.last}')):
                for env in ({}, dict(GIT_CONFIG=os.devnull)):
                    with self.subTest(keys=keys, form=args[0], env=env):
                        self.assert_stopped(self.fact(*args, cwd=clone, **env), old)
                        self.assertNotRegex(self.git_log.read_text(), 'rev-parse|cat-file')
                self.assertEqual(self.fact(*args).returncode, 0)
        self.assertEqual(self.missing_objects(clone), missing)


class InstructionTests(unittest.TestCase):
    """Every text that tells a PM what to do with a NEED CONTEXT section."""
    # Where each text's procedure starts and ends.
    TEXTS = {
        'claude-skills/review/SKILL.md': ('## 4b ', '\n## Retry rule'),
        'codex-skills/review/SKILL.md': ('For `NEED CONTEXT`,', 'Then repeat the review once'),
        'lib/pm.md': ("## Handling Codex's `NEED CONTEXT` block", '\n## Reporting'),
        'lib/pm-codex.md': ('if `NEED CONTEXT` lists', 'Repeat the review once'),
    }

    def procedure(self, name):
        start, end = self.TEXTS[name]
        text = (PLUGIN / name).read_text()
        self.assertEqual(text.count(start), 1, (name, start))
        return ' '.join(text.split(start)[1].split(end)[0].split())

    def test_each_procedure_sends_only_values_through_the_script(self):
        for name in self.TEXTS:
            with self.subTest(text=name):
                text = self.procedure(name)
                for wanted in ('[Nn]ever run or paste', r'repo-fact\.sh', r'pass(ing)? only (its|single-quoted) values',
                               'quot', '[Nn]o form fits', r'before `git fetch`', '(not found|is missing)', 'stop'):
                    self.assertRegex(text, wanted)
                # The old rule: run what is listed when it looks read-only.
                self.assertNotIn('read-only', text)

    def test_each_full_procedure_tells_a_refusal_from_a_result(self):
        # pm-codex.md refers to the skill for these.
        for name in list(self.TEXTS)[:3]:
            with self.subTest(text=name):
                text = self.procedure(name)
                for wanted in (r'exits 2 with a last stderr line .{0,20}`\(repo-fact: refused:',
                               r'`\(repo-fact: commit not found: …\)`', 'IFS is readonly', 'other nonzero',
                               "command's own", 'directory the review was called from', 'subdirectory', 'binary'):
                    self.assertRegex(text, wanted)
        self.assertIn("follow that skill's `NEED CONTEXT` rules", self.procedure('lib/pm-codex.md'))

    def test_the_skill_may_run_the_script_and_no_longer_the_gh_reads_it_replaces(self):
        front = (PLUGIN / 'claude-skills/review/SKILL.md').read_text().split('---')[1]
        allowed = re.findall(r'Bash\(([^:)]*):\*\)', front)
        self.assertIn('repo-fact.sh', allowed)
        self.assertEqual([entry for entry in allowed if entry.startswith('gh ')], ['gh pr view'])

    def test_every_form_in_the_help_is_accepted(self):
        text = subprocess.run([str(SCRIPT), '--help'], capture_output=True, text=True, check=True).stdout
        forms = re.findall(r'^  ([a-z-]+) (?:N|ID|A\.\.B|C)\b', text, re.M)
        self.assertEqual(len(forms), 11)
        for form in forms:
            with self.subTest(form=form):
                result = subprocess.run([str(SCRIPT), form], capture_output=True, text=True)
                self.assertEqual(result.stderr, f'(repo-fact: refused: wrong number of values for {form})\n')


if __name__ == '__main__':
    unittest.main()
