# GitHub initialization / release commands

Target repository:

```text
https://github.com/SHalimoosavi/SYJ-MINE
```

## Clone existing repository and replace working tree

```bash
git clone https://github.com/SHalimoosavi/SYJ-MINE.git
cd SYJ-MINE
git checkout -b release/v0.11.0-RC2
unzip /path/to/SYJ-Mining-Platform-v0.11.0-RC2.zip
cp -a SYJ-Mining-Platform-v0.11.0-RC2/. .
rm -rf SYJ-Mining-Platform-v0.11.0-RC2
python -m compileall -q .
python -m pytest -q
git status --short
git add .
git commit -m "release: v0.11.0-RC2"
git push -u origin release/v0.11.0-RC2
git tag -a v0.11.0-rc2 -m "SYJ-Mining-Platform v0.11.0-RC2"
git push origin v0.11.0-rc2
```

## Initialize a fresh local repository

Use this only if the remote repository is empty:

```bash
mkdir SYJ-MINE
cd SYJ-MINE
unzip /path/to/SYJ-Mining-Platform-v0.11.0-RC2.zip
cp -a SYJ-Mining-Platform-v0.11.0-RC2/. .
rm -rf SYJ-Mining-Platform-v0.11.0-RC2
git init -b main
git remote add origin https://github.com/SHalimoosavi/SYJ-MINE.git
python -m compileall -q .
python -m pytest -q
git add .
git commit -m "release: v0.11.0-RC2"
git push -u origin main
git tag -a v0.11.0-rc2 -m "SYJ-Mining-Platform v0.11.0-RC2"
git push origin v0.11.0-rc2
```

## GitHub Pages

After the first `main` push, enable GitHub Pages with **GitHub Actions** as the source. The Pages workflow publishes `docs/`.
