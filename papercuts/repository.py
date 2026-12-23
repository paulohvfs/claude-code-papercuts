"""Where a folder's git repository is, read from the files, without starting git."""
import os


def first_line(path):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def find(folder):
    """(checkout, git folder that its worktrees share) of the repository this folder is in, or (None, None)."""
    folder = os.path.realpath(folder)
    while True:
        dot = os.path.join(folder, ".git")
        if os.path.isdir(dot):
            return folder, os.path.realpath(dot)
        if os.path.isfile(dot):   # a linked worktree, a submodule or a separate git folder
            own = os.path.join(folder, first_line(dot)[len("gitdir:"):].strip())
            return folder, os.path.realpath(os.path.join(own, first_line(os.path.join(own, "commondir"))))
        if folder == os.path.dirname(folder):
            return None, None
        folder = os.path.dirname(folder)


def main_checkout(folder):
    """The checkout that a linked worktree was made from, the checkout itself otherwise, or the folder outside git."""
    checkout, shared = find(folder)
    if not checkout:
        return folder
    return os.path.dirname(shared) if os.path.basename(shared) == ".git" else checkout
