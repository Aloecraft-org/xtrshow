# ./tests/test_corpus.py
# License: Apache-2.0 (disclaimer at bottom of file)
"""
`! SET`, `! DEL` and `! APPEND` against config files nobody wrote for a test.

The files in tests/corpus/ are what npm, tsc, Maven, the .NET SDK, the
Android toolchain, pre-commit, pnpm, mkdocs and Ansible produce, plus one
GitHub workflow (see the README there). Every case is a patch a model might
send for such a file, checked four ways:

  * the result is exactly the file a person would have typed, given as the
    handful of text replacements that person would have made;
  * a reader that is not the editor (json, ElementTree, ruamel.yaml's
    loader) still accepts it;
  * the same patch a second time changes nothing;
  * `--revert` gives the original back, and so does a patch of the opposite
    directives, byte for byte.
"""
import hashlib
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from xtrshow.repatch import apply_changes, parse_multi_file_patch, revert_file

try:
    from ruamel.yaml import YAML
except ImportError:  # The YAML cases need the `xtrshow[yaml]` extra.
    YAML = None

CORPUS = Path(__file__).parent / "corpus"

# SHA-256 of each file as its tool produced it. A mismatch means the file was
# edited, or checked out with its line endings converted.
FILES = {
    "package.json": "0ac48acf68aa4240f2ebe1b4601105b5a47e77d8a6683d62d4a2a0742e91950f",
    "tsconfig.json": "7514d49faf24e84ee7c1b7a7eb3b62974a6d86a81d08f815c06c41c479112d42",
    "pom.xml": "48d82d65a18d139fb71c4dbec3f84579b89ef0fdb2b38c1469c3025e20f07398",
    "ConsoleApp.csproj": "8d5bb1bf8634e3fab11f1f50d464ec6ce923222265ffb946f26faa9528008b2c",
    "AndroidManifest.xml": "a58de6c37ec30e569b426c60969abbdb8afe7727f01280a0a451c2d65f22a03a",
    ".pre-commit-config.yaml": "8d958ac88a46c7465376a9d8b7dfc0a23565ab522249c31b25a95060ec1d887e",
    "pnpm-lock.yaml": "a3855ca2c9bdd27c6838aa1d4e2ba77b3ef5a90ff120bce9d9398b4ffec78e5b",
    "mkdocs.yml": "8d68d0d0c927853d57e4b30c8a753ab6adeceed6473752e4e95bb63f16cea726",
    "main.yml": "51789f3d0447b6e16a66b7475dcfac7139fe2fa6648375692ca3038b16a8ac74",
    "test.yml": "6112995f3ba1ecdb19be952eec495c9a5c01ce351e67d315ec450cfa7a42df71",
}

SYSTEM_JOB_SERVICE = "androidx.work.impl.background.systemjob.SystemJobService"
FOREGROUND_SERVICE = "androidx.work.impl.foreground.SystemForegroundService"
DIAGNOSTICS_RECEIVER = "androidx.work.impl.diagnostics.DiagnosticsReceiver"

# name -> (file, patch, by hand, undo)
#
# `by hand` is the same change as (old text, new text) pairs, each old text
# found exactly once. Written with "\n"; the file's own line ending is put in
# before comparing. `undo` is the patch that takes it all back, or None where
# a deletion from the middle cannot be put back in place by a directive.
CASES = {
    "package.json: a release": (
        "package.json",
        [
            '! SET .version = "1.1.0"',
            '! SET .scripts.test = "vitest run"',
            '! SET .scripts.format = "prettier --write ."',
            '! SET .dependencies.zod = "^3.23.8"',
            '! APPEND .keywords = "cli"',
            '! SET .engines = {"node": ">=20"}',
            "! DEL .devDependencies.typescript",
        ],
        [
            ('  "version": "1.0.0",\n', '  "version": "1.1.0",\n'),
            (
                '    "test": "echo \\"Error: no test specified\\" && exit 1",\n',
                '    "test": "vitest run",\n',
            ),
            (
                '    "lint": "eslint ."\n',
                '    "lint": "eslint .",\n    "format": "prettier --write ."\n',
            ),
            ('  "keywords": [],\n', '  "keywords": [\n    "cli"\n  ],\n'),
            (
                '    "eslint": "^10.16.0",\n    "typescript": "^7.0.2"\n',
                '    "eslint": "^10.16.0"\n',
            ),
            (
                '    "express": "^5.3.0"\n  }\n}',
                '    "express": "^5.3.0",\n    "zod": "^3.23.8"\n  },\n'
                '  "engines": {\n    "node": ">=20"\n  }\n}',
            ),
        ],
        [
            '! SET .version = "1.0.0"',
            '! SET .scripts.test = "echo \\"Error: no test specified\\" && exit 1"',
            "! DEL .scripts.format",
            "! DEL .dependencies.zod",
            "! DEL .keywords[0]",
            "! DEL .engines",
            '! SET .devDependencies.typescript = "^7.0.2"',
        ],
    ),
    "package.json: deletions": (
        "package.json",
        ["! DEL .main", "! DEL .devDependencies.eslint", "! DEL .scripts.test"],
        [
            ('  "main": "index.js",\n', ""),
            ('    "eslint": "^10.16.0",\n', ""),
            ('    "test": "echo \\"Error: no test specified\\" && exit 1",\n', ""),
        ],
        None,
    ),
    "tsconfig.json: compiler options": (
        "tsconfig.json",
        [
            '! SET .compilerOptions.target = "es2022"',
            '! SET .compilerOptions.outDir = "./dist"',
            '! APPEND .compilerOptions.types = "node"',
            '! SET .include = ["src"]',
        ],
        [
            ('    "target": "esnext",\n', '    "target": "es2022",\n'),
            ('    "types": [],\n', '    "types": [\n      "node"\n    ],\n'),
            (
                # The file ends its last option with a comma, so the new one
                # does too, and the comments in between are not disturbed.
                '    "skipLibCheck": true,\n  }\n}',
                '    "skipLibCheck": true,\n    "outDir": "./dist",\n  },\n'
                '  "include": [\n    "src"\n  ]\n}',
            ),
        ],
        [
            '! SET .compilerOptions.target = "esnext"',
            "! DEL .compilerOptions.outDir",
            "! DEL .compilerOptions.types[0]",
            "! DEL .include",
        ],
    ),
    "tsconfig.json: deletions": (
        "tsconfig.json",
        [
            "! DEL .compilerOptions.jsx",
            "! DEL .compilerOptions.skipLibCheck",
            "! DEL .compilerOptions.types",
        ],
        [
            ('    "jsx": "react-jsx",\n', ""),
            ('    "skipLibCheck": true,\n', ""),
            ('    "types": [],\n', ""),
        ],
        None,
    ),
    "pom.xml: versions and a dependency": (
        "pom.xml",
        [
            "! SET /project/version = 1.1.0",
            "! SET /project/properties/maven.compiler.release = 21",
            "! APPEND /project/dependencies = <dependency>"
            "<groupId>com.google.guava</groupId><artifactId>guava</artifactId>"
            "<version>33.3.0-jre</version></dependency>",
            "! SET //plugin[artifactId='maven-compiler-plugin']/version = 3.14.0",
            "! SET /project/description = Demo application",
        ],
        [
            ("  <version>1.0-SNAPSHOT</version>\n", "  <version>1.1.0</version>\n"),
            (
                "    <maven.compiler.release>17</maven.compiler.release>\n",
                "    <maven.compiler.release>21</maven.compiler.release>\n",
            ),
            (
                "      <artifactId>junit-jupiter-params</artifactId>\n"
                "      <scope>test</scope>\n"
                "    </dependency>\n",
                "      <artifactId>junit-jupiter-params</artifactId>\n"
                "      <scope>test</scope>\n"
                "    </dependency>\n"
                "    <dependency>\n"
                "      <groupId>com.google.guava</groupId>\n"
                "      <artifactId>guava</artifactId>\n"
                "      <version>33.3.0-jre</version>\n"
                "    </dependency>\n",
            ),
            (
                "          <artifactId>maven-compiler-plugin</artifactId>\n"
                "          <version>3.13.0</version>\n",
                "          <artifactId>maven-compiler-plugin</artifactId>\n"
                "          <version>3.14.0</version>\n",
            ),
            (
                # The sections of this file are a blank line apart, so the
                # new one is too.
                "  </build>\n</project>",
                "  </build>\n\n  <description>Demo application</description>\n</project>",
            ),
        ],
        [
            "! SET /project/version = 1.0-SNAPSHOT",
            "! SET /project/properties/maven.compiler.release = 17",
            "! DEL /project/dependencies/dependency[artifactId='guava']",
            "! SET //plugin[artifactId='maven-compiler-plugin']/version = 3.13.0",
            "! DEL /project/description",
        ],
    ),
    "pom.xml: deletions": (
        "pom.xml",
        [
            "! DEL //plugin[artifactId='maven-site-plugin']",
            "! DEL /project/dependencyManagement",
            "! DEL /project/url",
        ],
        [
            (
                "        <plugin>\n"
                "          <artifactId>maven-site-plugin</artifactId>\n"
                "          <version>3.12.1</version>\n"
                "        </plugin>\n",
                "",
            ),
            (
                # A section goes with one of the two blank lines around it.
                "  </properties>\n"
                "\n"
                "  <dependencyManagement>\n"
                "    <dependencies>\n"
                "      <dependency>\n"
                "        <groupId>org.junit</groupId>\n"
                "        <artifactId>junit-bom</artifactId>\n"
                "        <version>5.11.0</version>\n"
                "        <type>pom</type>\n"
                "        <scope>import</scope>\n"
                "      </dependency>\n"
                "    </dependencies>\n"
                "  </dependencyManagement>\n"
                "\n"
                "  <dependencies>\n",
                "  </properties>\n\n  <dependencies>\n",
            ),
            ("  <url>http://www.example.com</url>\n", ""),
        ],
        None,
    ),
    "ConsoleApp.csproj: retarget and add packages": (
        "ConsoleApp.csproj",
        [
            "! SET /Project/@Sdk = Microsoft.NET.Sdk.Web",
            "! SET /Project/PropertyGroup/TargetFramework = net9.0",
            "! SET /Project/PropertyGroup/LangVersion = latest",
            "! APPEND /Project = <ItemGroup>"
            '<PackageReference Include="Newtonsoft.Json" Version="13.0.3" />'
            '<PackageReference Include="Serilog" Version="4.0.0" />'
            "</ItemGroup>",
        ],
        [
            ('<Project Sdk="Microsoft.NET.Sdk">', '<Project Sdk="Microsoft.NET.Sdk.Web">'),
            (
                "    <TargetFramework>net8.0</TargetFramework>\n",
                "    <TargetFramework>net9.0</TargetFramework>\n",
            ),
            (
                "    <Nullable>enable</Nullable>\n",
                "    <Nullable>enable</Nullable>\n    <LangVersion>latest</LangVersion>\n",
            ),
            (
                # What `dotnet add package` writes: the new group between
                # blank lines, like the one before it.
                "  </PropertyGroup>\n\n</Project>",
                "  </PropertyGroup>\n"
                "\n"
                "  <ItemGroup>\n"
                '    <PackageReference Include="Newtonsoft.Json" Version="13.0.3" />\n'
                '    <PackageReference Include="Serilog" Version="4.0.0" />\n'
                "  </ItemGroup>\n"
                "\n"
                "</Project>",
            ),
        ],
        [
            "! SET /Project/@Sdk = Microsoft.NET.Sdk",
            "! SET /Project/PropertyGroup/TargetFramework = net8.0",
            "! DEL /Project/PropertyGroup/LangVersion",
            "! DEL /Project/ItemGroup",
        ],
    ),
    "ConsoleApp.csproj: deletions": (
        "ConsoleApp.csproj",
        ["! DEL /Project/PropertyGroup/ImplicitUsings", "! DEL /Project/PropertyGroup/OutputType"],
        [
            ("    <ImplicitUsings>enable</ImplicitUsings>\n", ""),
            ("    <OutputType>Exe</OutputType>\n", ""),
        ],
        None,
    ),
    "AndroidManifest.xml: attributes and a permission": (
        "AndroidManifest.xml",
        [
            "! SET /manifest/uses-sdk/@android:minSdkVersion = 21",
            "! APPEND /manifest = "
            '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />',
            f"! SET //service[@android:name='{SYSTEM_JOB_SERVICE}']/@android:exported = false",
            "! SET /manifest/application/@android:allowBackup = false",
            "! SET //provider/meta-data/@android:value = androidx.startup.v2",
        ],
        [
            (
                '    <uses-sdk android:minSdkVersion="14" />\n',
                '    <uses-sdk android:minSdkVersion="21" />\n',
            ),
            ("    <application>\n", '    <application android:allowBackup="false">\n'),
            (
                '                android:value="androidx.startup" />\n',
                '                android:value="androidx.startup.v2" />\n',
            ),
            (
                f'            android:name="{SYSTEM_JOB_SERVICE}"\n'
                '            android:directBootAware="false"\n'
                '            android:enabled="@bool/enable_system_job_service_default"\n'
                '            android:exported="true"\n',
                f'            android:name="{SYSTEM_JOB_SERVICE}"\n'
                '            android:directBootAware="false"\n'
                '            android:enabled="@bool/enable_system_job_service_default"\n'
                '            android:exported="false"\n',
            ),
            (
                "    </application>\n\n</manifest>",
                "    </application>\n"
                "\n"
                '    <uses-permission android:name="android.permission.POST_NOTIFICATIONS" />\n'
                "\n"
                "</manifest>",
            ),
        ],
        [
            "! SET /manifest/uses-sdk/@android:minSdkVersion = 14",
            "! DEL /manifest/uses-permission"
            "[@android:name='android.permission.POST_NOTIFICATIONS']",
            f"! SET //service[@android:name='{SYSTEM_JOB_SERVICE}']/@android:exported = true",
            "! DEL /manifest/application/@android:allowBackup",
            "! SET //provider/meta-data/@android:value = androidx.startup",
        ],
    ),
    "AndroidManifest.xml: deletions": (
        "AndroidManifest.xml",
        [
            f"! DEL //receiver[@android:name='{DIAGNOSTICS_RECEIVER}']",
            f"! DEL //service[@android:name='{FOREGROUND_SERVICE}']/@tools:ignore",
            "! DEL /manifest/uses-sdk",
            "! DEL /manifest/uses-permission[@android:name='android.permission.WAKE_LOCK']",
            "! DEL //provider",
        ],
        [
            (
                "        <receiver\n"
                f'            android:name="{DIAGNOSTICS_RECEIVER}"\n'
                '            android:directBootAware="false"\n'
                '            android:enabled="true"\n'
                '            android:exported="true"\n'
                '            android:permission="android.permission.DUMP"\n'
                '            tools:targetApi="n" >\n'
                "            <intent-filter>\n"
                '                <action android:name="androidx.work.diagnostics.REQUEST_DIAGNOSTICS" />\n'
                "            </intent-filter>\n"
                "        </receiver>\n",
                "",
            ),
            (
                # An attribute on a line of its own goes with its line.
                '            android:enabled="@bool/enable_system_foreground_service_default"\n'
                '            android:exported="false"\n'
                '            tools:ignore="MissingServiceExportedEqualsTrue"\n',
                '            android:enabled="@bool/enable_system_foreground_service_default"\n'
                '            android:exported="false"\n',
            ),
            (
                '    package="androidx.work" >\n'
                "\n"
                '    <uses-sdk android:minSdkVersion="14" />\n'
                "\n"
                '    <uses-permission android:name="android.permission.WAKE_LOCK" />\n',
                '    package="androidx.work" >\n\n',
            ),
            (
                # The first child, and the blank line that set it apart from
                # the second.
                "    <application>\n"
                "        <provider\n"
                '            android:name="androidx.startup.InitializationProvider"\n'
                '            android:authorities="${applicationId}.androidx-startup"\n'
                '            android:exported="false"\n'
                '            tools:node="merge" >\n'
                "            <meta-data\n"
                '                android:name="androidx.work.WorkManagerInitializer"\n'
                '                android:value="androidx.startup" />\n'
                "        </provider>\n"
                "\n"
                "        <service\n",
                "    <application>\n        <service\n",
            ),
        ],
        None,
    ),
    # pre-commit writes its dashes level with the key and four columns wide.
    ".pre-commit-config.yaml: a second repository": (
        ".pre-commit-config.yaml",
        [
            "! SET .repos[0].rev = v5.0.0",
            "! APPEND .repos[0].hooks = {id: check-json}",
            "! APPEND .repos = {repo: https://github.com/astral-sh/ruff-pre-commit,"
            " rev: v0.8.0, hooks: [{id: ruff, args: [--fix]}, {id: ruff-format}]}",
            "! SET .default_language_version.python = python3.12",
        ],
        [
            ("    rev: v3.2.0\n", "    rev: v5.0.0\n"),
            (
                "    -   id: check-added-large-files\n",
                "    -   id: check-added-large-files\n"
                "    -   id: check-json\n"
                "-   repo: https://github.com/astral-sh/ruff-pre-commit\n"
                "    rev: v0.8.0\n"
                "    hooks:\n"
                "    -   id: ruff\n"
                "        args:\n"
                "        -   --fix\n"
                "    -   id: ruff-format\n"
                "default_language_version:\n"
                "    python: python3.12\n",
            ),
        ],
        [
            "! DEL .default_language_version",
            "! DEL .repos[1]",
            "! DEL .repos[0].hooks[-1]",
            "! SET .repos[0].rev = v3.2.0",
        ],
    ),
    ".pre-commit-config.yaml: a hook removed": (
        ".pre-commit-config.yaml",
        ["! DEL .repos[0].hooks[1]"],
        [("    -   id: end-of-file-fixer\n", "")],
        None,
    ),
    # One line long. Everything added has to be laid out with no example.
    "mkdocs.yml: a site": (
        "mkdocs.yml",
        [
            "! SET .site_url = https://example.com/",
            "! SET .theme.name = material",
            "! APPEND .nav = {Home: index.md}",
            "! APPEND .nav = {About: about.md}",
            "! APPEND .plugins = search",
        ],
        [
            (
                "site_name: My Docs\n",
                "site_name: My Docs\n"
                "site_url: https://example.com/\n"
                "theme:\n"
                "  name: material\n"
                "nav:\n"
                "  - Home: index.md\n"
                "  - About: about.md\n"
                "plugins:\n"
                "  - search\n",
            ),
        ],
        ["! DEL .plugins", "! DEL .nav", "! DEL .theme", "! DEL .site_url"],
    ),
    # Ansible's role skeleton: more comment than data, and two `[]` whose
    # comments say to remove the brackets when adding to the list.
    "main.yml: a role filled in": (
        "main.yml",
        [
            "! SET .galaxy_info.author = Jane Doe",
            "! SET .galaxy_info.license = MIT",
            '! SET .galaxy_info.min_ansible_version = "2.14"',
            "! APPEND .galaxy_info.galaxy_tags = web",
            "! APPEND .dependencies = {role: geerlingguy.nginx}",
        ],
        [
            ("  author: your name\n", "  author: Jane Doe\n"),
            (
                "  license: license (GPL-2.0-or-later, MIT, etc)\n",
                "  license: MIT\n",
            ),
            ("  min_ansible_version: 2.2\n", '  min_ansible_version: "2.14"\n'),
            ("  galaxy_tags: []\n", "  galaxy_tags:\n    - web\n"),
            ("dependencies: []\n", "dependencies:\n  - role: geerlingguy.nginx\n"),
        ],
        [
            "! SET .dependencies = []",
            "! DEL .galaxy_info.galaxy_tags[0]",
            "! SET .galaxy_info.min_ansible_version = 2.2",
            "! SET .galaxy_info.license = license (GPL-2.0-or-later, MIT, etc)",
            "! SET .galaxy_info.author = your name",
        ],
    ),
    # The new key goes below the comments that belong to the key above it.
    "main.yml: a new key after a commented one": (
        "main.yml",
        ["! SET .galaxy_info.platforms = [{name: Ubuntu, versions: [jammy]}]"],
        [
            (
                "    #       Maximum 20 tags per role.\n",
                "    #       Maximum 20 tags per role.\n"
                "\n"
                "  platforms:\n"
                "    - name: Ubuntu\n"
                "      versions:\n"
                "        - jammy\n",
            ),
        ],
        ["! DEL .galaxy_info.platforms"],
    ),
    "main.yml: keys removed, one with its comments": (
        "main.yml",
        ["! DEL .galaxy_info.company", "! DEL .galaxy_info.galaxy_tags"],
        [
            ("  company: your company (optional)\n", ""),
            (
                "\n"
                "  galaxy_tags: []\n"
                "    # List tags for your role here, one per line. A tag is a keyword that describes\n"
                "    # and categorizes the role. Users find roles by searching for tags. Be sure to\n"
                "    # remove the '[]' above, if you add tags to this list.\n"
                "    #\n"
                "    # NOTE: A tag is limited to a single word comprised of alphanumeric characters.\n"
                "    #       Maximum 20 tags per role.\n",
                "",
            ),
        ],
        None,
    ),
    # A lock file: quoted and unquoted scalars, `{...}` on one line under
    # some keys and not others, entries set apart by blank lines.
    "pnpm-lock.yaml: a dependency added": (
        "pnpm-lock.yaml",
        [
            "! SET .settings.autoInstallPeers = false",
            '! SET .importers["."].dependencies.kind-of = {specifier: ^6.0.3, version: 6.0.3}',
            '! SET .packages["kind-of@6.0.3"] = {resolution: {integrity: sha512-abc==},'
            " engines: {node: '>=0.10.0'}}",
            '! SET .snapshots["kind-of@6.0.3"] = {}',
            '! SET .snapshots["is-odd@3.0.1"].dependencies.kind-of = 6.0.3',
        ],
        [
            ("  autoInstallPeers: true\n", "  autoInstallPeers: false\n"),
            (
                "        version: 3.0.1\n",
                "        version: 3.0.1\n"
                "      kind-of:\n"
                "        specifier: ^6.0.3\n"
                "        version: 6.0.3\n",
            ),
            (
                "    deprecated: use String.prototype.padStart()\n",
                "    deprecated: use String.prototype.padStart()\n"
                "\n"
                "  kind-of@6.0.3:\n"
                "    resolution: {integrity: sha512-abc==}\n"
                "    engines: {node: '>=0.10.0'}\n",
            ),
            (
                "      is-number: 6.0.0\n",
                "      is-number: 6.0.0\n      kind-of: 6.0.3\n",
            ),
            (
                "  left-pad@1.3.0: {}\n",
                "  left-pad@1.3.0: {}\n\n  kind-of@6.0.3: {}\n",
            ),
        ],
        [
            '! DEL .snapshots["is-odd@3.0.1"].dependencies.kind-of',
            '! DEL .snapshots["kind-of@6.0.3"]',
            '! DEL .packages["kind-of@6.0.3"]',
            '! DEL .importers["."].dependencies.kind-of',
            "! SET .settings.autoInstallPeers = true",
        ],
    ),
    "pnpm-lock.yaml: a dependency removed": (
        "pnpm-lock.yaml",
        [
            '! DEL .importers["."].devDependencies',
            '! DEL .packages["left-pad@1.3.0"]',
            '! DEL .snapshots["left-pad@1.3.0"]',
        ],
        [
            (
                "    devDependencies:\n"
                "      left-pad:\n"
                "        specifier: ^1.3.0\n"
                "        version: 1.3.0\n",
                "",
            ),
            (
                "\n"
                "  left-pad@1.3.0:\n"
                "    resolution: {integrity: sha512-XI5MPzVNApjAyhQzphX8BkmKsKUxD4LdyK24iZeQGinBN9yTQT3bFlCBy/aVx2HrNcqQGsdot8ghrjyrvMCoEA==}\n"
                "    deprecated: use String.prototype.padStart()\n",
                "",
            ),
            ("\n  left-pad@1.3.0: {}\n", ""),
        ],
        None,
    ),
    # A GitHub workflow written by hand: comments, steps set apart by blank
    # lines in one job and not in the other, a list on one line, `run: |`.
    "test.yml: a new Python and a lint step": (
        "test.yml",
        [
            '! APPEND .jobs.test.strategy.matrix.python-version = "3.13"',
            "! SET .jobs.test.strategy.fail-fast = false",
            "! SET .jobs.test.steps[0].uses = actions/checkout@v5",
            "! APPEND .jobs.test.steps = {name: Lint, run: ruff check .}",
            "! SET .permissions.pull-requests = write",
        ],
        [
            (
                '"3.11", "3.12"]\n\n    steps:\n      - uses: actions/checkout@v4\n',
                '"3.11", "3.12"]\n\n    steps:\n      - uses: actions/checkout@v5\n',
            ),
            (
                '        python-version: ["3.9", "3.10", "3.11", "3.12"]\n',
                '        python-version: ["3.9", "3.10", "3.11", "3.12", "3.13"]\n'
                "      fail-fast: false\n",
            ),
            (
                "        run: pytest tests/\n\n  # Windows is a supported platform",
                "        run: pytest tests/\n"
                "\n"
                "      - name: Lint\n"
                "        run: ruff check .\n"
                "\n"
                "  # Windows is a supported platform",
            ),
            (
                "permissions:\n  contents: read\n",
                "permissions:\n  contents: read\n  pull-requests: write\n",
            ),
        ],
        [
            "! DEL .permissions.pull-requests",
            "! DEL .jobs.test.steps[-1]",
            "! SET .jobs.test.steps[0].uses = actions/checkout@v4",
            "! DEL .jobs.test.strategy.fail-fast",
            "! DEL .jobs.test.strategy.matrix.python-version[-1]",
        ],
    ),
    "test.yml: a script cut to one line, and a key removed": (
        "test.yml",
        [
            '! SET .jobs.test.steps[2].run = pip install -e ".[test]"',
            "! DEL .jobs.test-windows.strategy.fail-fast",
        ],
        [
            (
                "        run: |\n"
                "          python -m pip install --upgrade pip\n"
                "          pip install -e .[test]\n",
                '        run: pip install -e ".[test]"\n',
            ),
            ("      fail-fast: false\n", ""),
        ],
        None,
    ),
}

ROUND_TRIPS = [name for name, case in CASES.items() if case[3] is not None]


def original(name):
    return (CORPUS / (name + ".sample")).read_bytes()


def newline_of(raw):
    return b"\r\n" if b"\r\n" in raw else b"\n"


def by_hand(raw, pairs):
    """`raw` after the (old, new) replacements, in the file's own line ending."""
    newline = newline_of(raw)
    for old, new in pairs:
        old = old.encode("utf-8").replace(b"\n", newline)
        new = new.encode("utf-8").replace(b"\n", newline)
        assert raw.count(old) == 1, f"expected exactly once: {old!r}"
        raw = raw.replace(old, new)
    return raw


def run(name, directives):
    """Apply the directives to `name` in the cwd; return each one's status."""
    patch = f"--- a/{name}\n" + "\n".join(directives) + "\n"
    results = apply_changes(parse_multi_file_patch(patch))
    return [item["status"] for result in results for item in result["items"]]


def without_comments(text):
    """JSON-with-comments as plain JSON, by a reader that is not the editor's."""
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\":
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif text.startswith("//", i):
            i = text.find("\n", i)
            continue
        elif text.startswith("/*", i):
            i = text.find("*/", i) + 2
            continue
        else:
            out.append(ch)
        i += 1
    plain = "".join(out)
    # A comma that only whitespace separates from a closing bracket.
    for closer in "}]":
        parts = plain.split(closer)
        plain = closer.join(
            p.rstrip()[:-1] if i < len(parts) - 1 and p.rstrip().endswith(",") else p
            for i, p in enumerate(parts)
        )
    return plain


def is_yaml(name):
    return name.endswith((".yaml", ".yml"))


def read_independently(name, raw):
    """Parse with something other than the editor; raises if it cannot."""
    if name.endswith(".json"):
        return json.loads(without_comments(raw.decode("utf-8")))
    if is_yaml(name):
        return list(YAML(typ="safe", pure=True).load_all(raw.decode("utf-8")))
    return ET.fromstring(raw)


@pytest.fixture
def work(tmp_path, monkeypatch):
    d = tmp_path / "work"
    d.mkdir()
    monkeypatch.chdir(d)

    def place(name):
        if is_yaml(name) and YAML is None:
            pytest.skip('needs pip install "xtrshow[yaml]"')
        shutil.copyfile(CORPUS / (name + ".sample"), d / name)
        return d / name

    return place


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_corpus_is_as_its_tools_wrote_it(name):
    assert hashlib.sha256(original(name)).hexdigest() == FILES[name]


@pytest.mark.parametrize("name", sorted(FILES))
def test_the_independent_reader_accepts_the_untouched_file(name):
    if is_yaml(name) and YAML is None:
        pytest.skip('needs pip install "xtrshow[yaml]"')
    read_independently(name, original(name))


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_result_is_what_a_person_would_have_typed(work, case):
    name, patch, pairs, _ = CASES[case]
    target = work(name)
    assert run(name, patch) == ["APPLIED"] * len(patch)
    after = target.read_bytes()
    assert after == by_hand(original(name), pairs)
    read_independently(name, after)


@pytest.mark.parametrize("case", ROUND_TRIPS)
def test_the_same_patch_again_changes_nothing(work, case):
    name, patch, _, _ = CASES[case]
    target = work(name)
    run(name, patch)
    after = target.read_bytes()
    assert run(name, patch) == ["SKIPPED"] * len(patch)
    assert target.read_bytes() == after


@pytest.mark.parametrize("case", sorted(CASES))
def test_revert_gives_back_every_byte(work, case):
    name, patch, _, _ = CASES[case]
    target = work(name)
    run(name, patch)
    assert target.read_bytes() != original(name)
    revert_file(name)
    assert target.read_bytes() == original(name)


@pytest.mark.parametrize("case", ROUND_TRIPS)
def test_the_opposite_patch_gives_back_every_byte(work, case):
    """
    Not through a backup this time: each edit undone by the directive that
    reverses it. Whatever an edit adds, down to a comma, a blank line or an
    indent, the reverse edit has to take away again.
    """
    name, patch, _, undo = CASES[case]
    target = work(name)
    run(name, patch)
    assert run(name, undo) == ["APPLIED"] * len(undo)
    assert target.read_bytes() == original(name)


# Copyright Michael Godfrey 2026 | aloecraft.org <michael@aloecraft.org>
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
