import importlib.util
import json
import os
import subprocess
import tempfile
from fnmatch import fnmatchcase
from pathlib import Path
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('dispatch', Path(__file__).resolve().parents[1]/'dispatch.py')
dispatch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dispatch)


class DispatchTests(unittest.TestCase):
    def test_inactivity_is_restored_before_notifying(self):
        with patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'disabled_inactivity'})), \
             patch.object(dispatch.subprocess, 'run') as run:
            dispatch.dispatch('pi', 'arch')
        self.assertEqual([call.args[0][2] for call in run.call_args_list], ['enable', 'run'])

    def test_manual_disable_is_respected(self):
        with patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'disabled_manually'})), \
             patch.object(dispatch.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'intentionally disabled'):
                dispatch.dispatch('pi', 'arch')
        run.assert_not_called()

    def test_tag_caller_dispatches_main(self):
        for project, tag in [('motrix', 'motrix-v2.0.1-1'), ('shotori', 'shotori-v0.23.0-2')]:
            with self.subTest(project=project), \
                 patch.dict(os.environ, {'GITHUB_REF': 'refs/tags/'+tag, 'GITHUB_REF_TYPE': 'tag'}), \
                 patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'active'})), \
                 patch.object(dispatch.subprocess, 'run') as run:
                dispatch.main([project, 'arch'])
                run.assert_called_once_with(
                    ['gh', 'workflow', 'run', 'downstream.yml', '-R', 'fansion314/packages',
                     '--ref', 'main', '-f', 'project='+project, '-f', 'platform=arch'], check=True)

    def test_shotori_push_tag_triggers_release(self):
        workflow = (Path(__file__).resolve().parents[2]/'.github/workflows/release.yml').read_text()
        tags = json.loads(workflow.split('    tags: ', 1)[1].splitlines()[0].replace("'", '"'))
        self.assertTrue(any(fnmatchcase('shotori-v0.23.0-2', pattern) for pattern in tags))

    def test_internal_and_support_packages_are_accepted(self):
        for project in ['motrix', 'deepseek-harness', 'bitwarden', 'obsidian',
                        'python-pptx', 'fansionia-keyring', 'clash-momo', 'mihomomo', 'bw-agent',
                        'mygo-music', 'longbridge', 'pura', 'shotori', 'microsoft-edge', 'orca-ade']:
            with self.subTest(project=project), \
                 patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'active'})), \
                 patch.object(dispatch.subprocess, 'run') as run:
                dispatch.main([project, 'arch'])
                self.assertIn('project='+project, run.call_args.args[0])

    def test_downstream_channels(self):
        workflow = (Path(__file__).resolve().parents[2]/'.github/workflows/downstream.yml').read_text()
        script = workflow.split('        run: |\n', 1)[1].split('\n  aur:', 1)[0]
        for project, platform, outputs in [
            ('', 'all', ['aur=true', 'homebrew=true']),
            ('clash-momo', 'all', ['aur=true', 'homebrew=false']),
            ('mihomomo', 'macos', None),
            ('mihomomo', 'all', ['aur=true', 'homebrew=false']),
            ('bw-agent', 'macos', ['aur=false', 'homebrew=true']),
            ('bw-agent', 'arch', ['aur=true', 'homebrew=false']),
            ('bw-agent', 'all', ['aur=true', 'homebrew=true']),
            ('microsoft-edge', 'arch', ['aur=false', 'homebrew=false']),
            ('orca-ade', 'arch', ['aur=true', 'homebrew=false']),
            ('pura', 'arch', ['aur=true', 'homebrew=false']),
            ('pura', 'macos', None),
            ('shotori', 'arch', ['aur=true', 'homebrew=false']),
            ('shotori', 'all', ['aur=true', 'homebrew=false']),
            ('shotori', 'macos', None),
            ('clash-momo', 'macos', None), ('clash-momo', 'windows', None),
            ('dnr', 'all', None), ('unregistered', 'arch', None),
        ]:
            with self.subTest(project=project, platform=platform), tempfile.TemporaryDirectory() as tmp:
                target = Path(tmp)/'outputs'
                result = subprocess.run(['bash', '-e', '-c', script], env={
                    'GITHUB_OUTPUT': str(target), 'PROJECT': project, 'PLATFORM': platform})
                self.assertEqual(result.returncode, 2 if outputs is None else 0)
                if outputs is not None:
                    self.assertEqual(target.read_text().splitlines(), outputs)

    def test_internal_package_does_not_restore_manual_disable(self):
        with patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'disabled_manually'})), \
             patch.object(dispatch.subprocess, 'run') as run:
            with self.assertRaisesRegex(RuntimeError, 'intentionally disabled'):
                dispatch.main(['motrix', 'arch'])
        run.assert_not_called()

    def test_active_workflow_needs_only_dispatch(self):
        with patch.object(dispatch.subprocess, 'check_output', return_value=json.dumps({'state':'active'})), \
             patch.object(dispatch.subprocess, 'run') as run:
            dispatch.main(['bw-agent', 'macos'])
        self.assertEqual(run.call_count, 1)
        self.assertIn('platform=macos', run.call_args.args[0])

    def test_retired_platforms_do_not_dispatch(self):
        for project, platform in [('mihomomo', 'macos'), ('clash-momo', 'windows'), ('clash-momo', 'macos'), ('shotori', 'macos')]:
            with self.subTest(project=project, platform=platform), patch.object(dispatch, 'dispatch') as notify:
                with self.assertRaises(SystemExit):
                    dispatch.main([project, platform])
                notify.assert_not_called()

    def test_only_overlapping_uploads_wait_and_never_block_each_other(self):
        commit = 'a'*40
        runs = {'workflow_runs': [dict(id=i, head_sha=commit, event='push') for i in [1, 2, 3]]}
        upload = {'jobs': [dict(name='publish', status='in_progress')]}
        notifying = {'jobs': [dict(name='sync', status='in_progress')]}
        responses = [json.dumps(item) for item in [runs, upload, notifying, notifying]]
        with patch.object(dispatch.subprocess, 'check_output', side_effect=responses) as query, \
             patch.object(dispatch.time, 'sleep') as sleep:
            dispatch.group_uploads(commit, '1')
        sleep.assert_called_once()
        self.assertEqual(query.call_count, 4)
        self.assertNotIn('runs/1/jobs', str(query.call_args_list))

    def test_batch_discovery_timeout_does_not_suppress_dispatch(self):
        with patch.dict(os.environ, BATCH_COMMIT='a'*40, GITHUB_RUN_ID='1'), \
             patch.object(dispatch.subprocess, 'check_output', side_effect=subprocess.TimeoutExpired('gh', 6)), \
             patch.object(dispatch, 'dispatch') as notify:
            dispatch.main(['pura', 'arch'])
        notify.assert_called_once_with('pura', 'arch')
