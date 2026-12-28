import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.environ.get('L4D2_SCRIPTS_DIR', ROOT)   # permite probar otra copia de los scripts
NAMES = ('build-linux.sh', 'run-linux.sh', 'install-bazzite.sh', 'install-desktop.sh')

# python/pip del .venv falso: registra cada llamada y responde segun el escenario.
VENV_PYTHON = textwrap.dedent('''\
    #!/usr/bin/env bash
    echo "python $*" >> "{log}"
    case "$1" in
      -c) [ "{imports}" = 1 ]; exit ;;
      -m) [ "{pip}" = 1 ]; exit ;;
    esac
    exit 0
''')
STUBS = {
    'distrobox': '#!/usr/bin/env bash\n'
                 'case "$1" in list) echo l4d2-loader;; enter) shift 3; exec "$@";; esac\n',
    'sudo': '#!/usr/bin/env bash\nexit 0\n',
    'dnf': '#!/usr/bin/env bash\nexit 0\n',
    'desktop-file-validate': '#!/usr/bin/env bash\nexit 0\n',
    'update-desktop-database': '#!/usr/bin/env bash\nexit 0\n',
}


def executable(path, text):
    with open(path, 'w') as file:
        file.write(text)
    os.chmod(path, 0o755)


@unittest.skipUnless(shutil.which('bash'), 'bash no disponible')
class SyntaxTests(unittest.TestCase):
    def test_every_script_has_valid_syntax(self):
        for name in NAMES:
            with self.subTest(script=name):
                result = subprocess.run(['bash', '-n', os.path.join(SCRIPTS, name)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


@unittest.skipUnless(shutil.which('bash'), 'bash no disponible')
@unittest.skipIf(os.path.exists('/run/ostree-booted') or shutil.which('rpm-ostree'),
                 'host inmutable: run-linux.sh redirige a Bazzite')
class LaunchScriptTests(unittest.TestCase):
    def sandbox(self, script, imports=1, pip=1):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.log = os.path.join(self.dir, 'calls.log')
        shutil.copy(os.path.join(SCRIPTS, script), self.dir)
        with open(os.path.join(self.dir, 'requirements.txt'), 'w') as file:
            file.write('flet[desktop]==0.0.0\nPillow==0.0.0\n')
        os.makedirs(os.path.join(self.dir, '.venv', 'bin'))
        executable(os.path.join(self.dir, '.venv', 'bin', 'python'),
                   VENV_PYTHON.format(log=self.log, imports=imports, pip=pip))
        executable(os.path.join(self.dir, '.venv', 'bin', 'pip'),
                   '#!/usr/bin/env bash\necho "pip $*" >> "%s"\n[ "%s" = 1 ]\n' % (self.log, pip))
        os.makedirs(os.path.join(self.dir, 'stubs'))
        for name, body in STUBS.items():
            executable(os.path.join(self.dir, 'stubs', name), body)

    def run_script(self, script, *args, stdin=''):
        env = dict(os.environ, PYTHON=sys.executable,
                   PATH=os.path.join(self.dir, 'stubs') + os.pathsep + os.environ['PATH'],
                   XDG_DATA_HOME=os.path.join(self.dir, 'data'))
        env.pop('DISTROBOX_ENTER_PATH', None)
        return subprocess.run(['bash', os.path.join(self.dir, script), *args], cwd=self.dir,
                              env=env, input=stdin, capture_output=True, text=True, timeout=60)

    def calls(self):
        try:
            with open(self.log) as file:
                return file.read().splitlines()
        except FileNotFoundError:
            return []

    def test_run_linux_installs_requirements_when_the_venv_lacks_them(self):
        self.sandbox('run-linux.sh', imports=0)
        result = self.run_script('run-linux.sh', 'hola')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertIn('python -m pip install -r requirements.txt', calls)
        self.assertEqual(calls[-1], 'python main.py hola')      # y despues arranca la app

    def test_run_linux_does_not_reinstall_when_dependencies_are_present(self):
        self.sandbox('run-linux.sh', imports=1)
        result = self.run_script('run-linux.sh')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([call for call in self.calls() if ' pip ' in call], [])
        self.assertEqual(self.calls()[-1], 'python main.py')

    def test_run_linux_stops_and_keeps_the_venv_when_pip_fails(self):
        self.sandbox('run-linux.sh', imports=0, pip=0)
        result = self.run_script('run-linux.sh')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('python main.py', self.calls())
        self.assertTrue(os.path.isdir(os.path.join(self.dir, '.venv')))

    def test_bazzite_installer_installs_requirements_and_verifies_pillow(self):
        self.sandbox('install-bazzite.sh')
        result = self.run_script('install-bazzite.sh', stdin='s\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        calls = self.calls()
        self.assertIn('python -m pip install -r requirements.txt', calls)
        self.assertIn('python -c import flet, PIL', calls)

    def test_bazzite_generated_launcher_uses_shared_launcher(self):
        self.sandbox('install-bazzite.sh')
        shutil.copy(os.path.join(SCRIPTS, 'run-linux.sh'), self.dir)
        result = self.run_script('install-bazzite.sh', stdin='s\n')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with open(os.path.join(self.dir, 'launch-bazzite.sh')) as file:
            launcher = file.read()
        self.assertIn('exec bash ./run-linux.sh', launcher)
        self.assertEqual(subprocess.run(['bash', '-n', os.path.join(self.dir, 'launch-bazzite.sh')]).returncode, 0)

    def test_bazzite_installer_does_not_hide_a_pip_failure(self):
        self.sandbox('install-bazzite.sh', pip=0)
        result = self.run_script('install-bazzite.sh', stdin='s\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Dependencias instaladas', result.stdout)

    def test_bazzite_installer_fails_when_the_app_cannot_import_its_dependencies(self):
        self.sandbox('install-bazzite.sh', imports=0)
        result = self.run_script('install-bazzite.sh', stdin='s\n')
        self.assertNotEqual(result.returncode, 0)


if __name__ == '__main__':
    unittest.main()
