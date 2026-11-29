# Corpus of real config files

Files that `tests/test_corpus.py` edits with `! SET`, `! DEL` and `! APPEND`.
None of them was written for the tests. Each is what the ecosystem's own tool
produces, so it carries that tool's habits (indentation, blank lines, comments,
line endings, a byte-order mark) rather than the habits of whoever wrote the
editor. They are kept byte for byte: see `.gitattributes`, and the checksums
in the test.

Each is stored with `.sample` added to its name, and the test copies it out
under its real one. A `package.json` or a `pom.xml` sitting in the repository
under that name would be read by GitHub as this project's own dependencies.

| File | Where it came from |
| --- | --- |
| `package.json` | `npm init -y` (npm 10.9), then `npm install --save-dev typescript eslint`, `npm install express`, and `npm pkg set` for two scripts. |
| `tsconfig.json` | `tsc --init` (TypeScript 7.0). JSON with comments and a trailing comma. |
| `pom.xml` | `mvn archetype:generate` with `maven-archetype-quickstart` 1.5 (Maven 3.9). |
| `ConsoleApp.csproj` | The console template in `Microsoft.DotNet.Common.ProjectTemplates.8.0` 8.0.428 (MIT, © Microsoft Corporation), with its template conditions resolved the way `dotnet new console` resolves them by default. `dotnet` itself was not run. UTF-8 with a byte-order mark and CRLF line endings, as shipped. |
| `AndroidManifest.xml` | The manifest inside `androidx.work:work-runtime:2.9.1` (`.aar` from Google's Maven repository), unchanged. Apache-2.0, © The Android Open Source Project; the notice is at the top of the file. |

To add a file: generate it with its tool, commit it unchanged as
`<real name>.sample`, and add its checksum and at least one case to
`tests/test_corpus.py`.
