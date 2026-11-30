"""Levenshtein alignment with backtrace -> S/D/I/C counts and an op list for diff views."""
from __future__ import annotations

from dataclasses import dataclass

# op codes
C, S, D, I = "C", "S", "D", "I"  # correct, substitution, deletion, insertion


@dataclass
class Alignment:
    ops: list[tuple[str, str | None, str | None]]  # (op, ref_token, hyp_token)
    hits: int
    subs: int
    dels: int
    ins: int

    @property
    def ref_len(self) -> int:
        return self.hits + self.subs + self.dels

    @property
    def error_rate(self) -> float | None:
        n = self.ref_len
        if n == 0:
            return None if self.ins == 0 else float("inf")
        return (self.subs + self.dels + self.ins) / n


_BP = {0: C, 1: S, 2: D, 3: I}


def align(ref: list[str], hyp: list[str]) -> Alignment:
    """Minimum edit distance; among equal-cost paths, prefer the one with the most hits
    (gives more readable diffs). O(n*m) time; backpointers stored as one bytearray per row.

    Score = errors * K - hits, with K larger than any possible hit count, so minimizing
    the score minimizes errors first and maximizes hits second.
    """
    n, m = len(ref), len(hyp)
    K = n + m + 2
    E = K  # cost of one error
    prev = [j * E for j in range(m + 1)]
    back: list[bytearray] = [bytearray([3] * (m + 1))]  # row 0: insertions
    back[0][0] = 0
    for i in range(1, n + 1):
        cur = [i * E] + [0] * m
        bp = bytearray(m + 1)
        bp[0] = 2  # deletion
        r = ref[i - 1]
        for j in range(1, m + 1):
            if r == hyp[j - 1]:
                best, code = prev[j - 1] - 1, 0
            else:
                best, code = prev[j - 1] + E, 1
            if prev[j] + E < best:
                best, code = prev[j] + E, 2
            if cur[j - 1] + E < best:
                best, code = cur[j - 1] + E, 3
            cur[j] = best
            bp[j] = code
        back.append(bp)
        prev = cur

    ops: list[tuple[str, str | None, str | None]] = []
    i, j = n, m
    while i > 0 or j > 0:
        code = _BP[back[i][j]] if (i > 0 and j > 0) else (D if i > 0 else I)
        if code in (C, S):
            ops.append((code, ref[i - 1], hyp[j - 1]))
            i, j = i - 1, j - 1
        elif code == D:
            ops.append((D, ref[i - 1], None))
            i -= 1
        else:
            ops.append((I, None, hyp[j - 1]))
            j -= 1
    ops.reverse()
    counts = {C: 0, S: 0, D: 0, I: 0}
    for op, _, _ in ops:
        counts[op] += 1
    return Alignment(ops=ops, hits=counts[C], subs=counts[S], dels=counts[D], ins=counts[I])


def align_prefix(ref: list[str], hyp: list[str]) -> Alignment:
    """Align ``hyp`` against the best-matching *prefix* of ``ref``.

    For audio that was only partly streamed (paused / stopped), reference words after the
    heard part were never spoken to the engine, so they must not count as deletions. Picks the
    prefix length i minimizing (errors, -hits) of hyp vs ref[:i]; ties prefer the longer prefix.
    """
    n, m = len(ref), len(hyp)
    K = n + m + 2
    # row-wise DP keeping only the last column (score of hyp vs ref[:i]) for every i
    prev = [j * K for j in range(m + 1)]
    best_i, best = 0, prev[m]
    for i in range(1, n + 1):
        cur = [i * K] + [0] * m
        r = ref[i - 1]
        for j in range(1, m + 1):
            diag = prev[j - 1] + (-1 if r == hyp[j - 1] else K)
            cur[j] = min(diag, prev[j] + K, cur[j - 1] + K)
        if cur[m] <= best:
            best_i, best = i, cur[m]
        prev = cur
    return align(ref[:best_i], hyp)
