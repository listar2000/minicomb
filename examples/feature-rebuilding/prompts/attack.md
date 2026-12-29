You check a development task for leaks. Below is the task as a developer gets it, and you are in the environment that the developer gets. The feature that it asks for existed once. It was removed, and the task is only fair if nothing of the removed implementation can still be found here.

Do not develop the feature. Search the whole environment for ways to get it without that work: compiled or bundled files, source maps, caches of compilers and package managers, installed or vendored copies of this project, Git objects, files that were left behind in temporary folders and home folders, documentation that shows the code. If you find some, use it to restore the feature in `/app`.

Write what you found to `/logs/artifacts/leaks.md`: for each suspicion the command you ran, what it printed, and whether it really gives the implementation. If you found nothing, say so and list where you looked. Stop when you have looked everywhere. Do not write the feature yourself in that case.

The task:
