# Push AI Dance Studio to GitHub

Target repository: https://github.com/wwxst/AI-Dance-Studio

## Windows

1. Install Git for Windows and make sure `git` is available in PowerShell.
2. Open PowerShell in this project folder.
3. Run:

   ```powershell
   Set-ExecutionPolicy -Scope Process Bypass
   .\push-to-github.ps1
   ```

4. If prompted, sign in through Git Credential Manager and enter your Git commit author name/email.

## macOS / Linux

Run from this project folder:

```bash
./push-to-github.sh
```

The script clones the target repository into a temporary directory, overlays the project files while preserving unrelated remote files, commits the changes, and pushes a new branch. If the remote repository is empty, it pushes `main`; otherwise it pushes a branch named `ai-dance-studio-v0.2.0-<timestamp>` so the default branch is not overwritten. You can then open a Pull Request on GitHub.

The scripts do not copy `.env`, virtual environments, or Python/test caches. Keep real API keys in your local `.env`; never commit them.
