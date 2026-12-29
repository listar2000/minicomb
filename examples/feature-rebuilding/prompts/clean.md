You prepare the environment of a development task. A feature was taken out of a codebase, and a developer will build it again. `original/` is the codebase with the feature, `start/` is what the developer gets, and `setup.sh` installs the dependencies in the image of the task, where `start/` is in `/app`.

Make sure that nothing in that image gives the removed implementation away. Compare `original/` and `start/` to see what was removed, build the environment as the task does (`rm -rf /app && cp -r start /app && cd /app && bash /workspace/setup.sh`), and look everywhere:

- compiled, bundled or minified output, source maps and type declarations, also those that the project keeps in its repository;
- caches of compilers and package managers, and vendored copies;
- installed copies of this same project, in any version, for example as a dependency of a dependency in `node_modules` or `site-packages`;
- files that an earlier agent left behind;
- the project's own tests, fixtures, examples and documentation of the feature.

Remove what you find: from `start/` if it is there, or at the end of `setup.sh` if it comes from an installation. If you delete or shorten a file in `start/`, add it to `left_out` in `feature.json`, unless the feature needs it to work. Keep everything that a finished implementation needs to be built, run and tested without a network, such as packages, shared fixtures and build scripts. Whatever `tests/run.sh` calls has to be there too.

Change only `start/`, `setup.sh`, and `left_out` and `still_works` in `feature.json`. Do not add files to `start/`. If all is clean already, change nothing.
