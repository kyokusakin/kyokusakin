import json
import os
import random
import sys
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

ROWS = 7
MIDDLE_ROW = 3
CELL = 16
DOT = 12
STEP_MS = 100
START_LENGTH = 4
SEARCH_ROUNDS = 300
SEARCH_WORK = 600_000

LEVELS = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}

QUERY = """
query($login: String!) {
  user(login: $login) {
    contributionsCollection {
      contributionCalendar {
        weeks { contributionDays { weekday contributionLevel } }
      }
    }
  }
}
"""

Cell = tuple[int, int]
Grid = list[list[int | None]]
MOVES: tuple[Cell, ...] = ((1, 0), (0, 1), (0, -1), (-1, 0))


@dataclass(frozen=True)
class Theme:
    snake: str
    border: str
    levels: tuple[str, str, str, str, str]


THEMES = {
    "light": Theme("#5b8fd6", "#1b1f230a", ("#f4eff6", "#fbd3e0", "#f59ebb", "#e26d97", "#b8436f")),
    "dark": Theme("#e9e6ef", "#1b1f230a", ("#24213a", "#5a3d5c", "#9b4f78", "#e26d97", "#f7b2cb")),
}


@dataclass(frozen=True)
class Run:
    path: list[Cell]
    start: int
    eaten: dict[Cell, int]
    grown: list[int]

    @property
    def end(self) -> int:
        return len(self.path) - 1

    @property
    def length(self) -> int:
        return START_LENGTH + len(self.grown)


def fetch_calendar(login: str, token: str) -> Grid:
    request = urllib.request.Request(
        "https://api.github.com/graphql",
        data=json.dumps({"query": QUERY, "variables": {"login": login}}).encode(),
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "growing-snake",
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    if payload.get("errors"):
        raise RuntimeError(payload["errors"])
    weeks = payload["data"]["user"]["contributionsCollection"]["contributionCalendar"]["weeks"]
    grid: Grid = []
    for week in weeks:
        column: list[int | None] = [None] * ROWS
        for day in week["contributionDays"]:
            column[day["weekday"]] = LEVELS[day["contributionLevel"]]
        grid.append(column)
    return grid


def inside(cell: Cell, width: int) -> bool:
    col, row = cell
    return -1 <= col <= width and -2 <= row <= ROWS + 1


def way_out(cell: Cell, width: int) -> tuple[int, Cell]:
    # The snake enters and leaves the picture through the top, left or right edge;
    # the progress bar runs along the bottom edge.
    col, row = cell
    return min((row + 3, (0, -1)), (col + 2, (-1, 0)), (width + 1 - col, (1, 0)))


def two_opt(order: list[int], cost: list[list[int]]) -> bool:
    improved = False
    for i in range(len(order) - 2):
        for j in range(i + 2, len(order) if i else len(order) - 1):
            a, b, c, d = order[i], order[i + 1], order[j], order[(j + 1) % len(order)]
            if cost[a][c] + cost[b][d] < cost[a][b] + cost[c][d]:
                order[i + 1 : j + 1] = order[j:i:-1]
                improved = True
    return improved


def or_opt(order: list[int], cost: list[list[int]]) -> bool:
    improved = False
    for size in (1, 2, 3):
        for i in range(1, len(order) - size + 1):
            piece = order[i : i + size]
            before, after = order[i - 1], order[(i + size) % len(order)]
            saved = cost[before][piece[0]] + cost[piece[-1]][after] - cost[before][after]
            rest = order[:i] + order[i + size :]
            best: tuple[int, int, list[int]] | None = None
            for j in range(len(rest)):
                p, q = rest[j], rest[(j + 1) % len(rest)]
                for part in (piece, piece[::-1]):
                    delta = cost[p][part[0]] + cost[part[-1]][q] - cost[p][q] - saved
                    if delta < 0 and (best is None or delta < best[0]):
                        best = (delta, j, part)
            if best:
                order[:] = rest[: best[1] + 1] + best[2] + rest[best[1] + 1 :]
                improved = True
    return improved


def tours(food: list[Cell], width: int) -> Iterator[list[Cell]]:
    # Node 0 is the outside of the picture: every tour starts and ends off screen.
    # Tours of equal length can differ in how often the body blocks the head.
    if not food:
        return
    nodes = len(food) + 1
    cost = [[0] * nodes for _ in range(nodes)]
    for a in range(1, nodes):
        cost[0][a] = cost[a][0] = way_out(food[a - 1], width)[0]
        for b in range(a + 1, nodes):
            (x0, y0), (x1, y1) = food[a - 1], food[b - 1]
            cost[a][b] = cost[b][a] = abs(x0 - x1) + abs(y0 - y1)

    def improve(order: list[int]) -> list[int]:
        while two_opt(order, cost) | or_opt(order, cost):
            pass
        return order

    def total(order: list[int]) -> int:
        return sum(cost[a][b] for a, b in zip(order, order[1:] + order[:1]))

    best = [0]
    left = set(range(1, nodes))
    while left:
        here = best[-1]
        best.append(min(left, key=lambda node: (cost[here][node], node)))
        left.remove(best[-1])
    best = improve(best)
    seen = {tuple(best)}
    yield [food[node - 1] for node in best[1:]]
    rng = random.Random(0)
    for _ in range(min(SEARCH_ROUNDS, SEARCH_WORK // nodes**2) if nodes > 3 else 0):
        i, j, k = sorted(rng.sample(range(1, nodes), 3))
        order = improve(best[:i] + best[j:k] + best[i:j] + best[k:])
        if total(order) <= total(best):
            best = order
            if tuple(order) not in seen:
                seen.add(tuple(order))
                yield [food[node - 1] for node in order[1:]]


def behind(cell: Cell, move: Cell, then: Cell) -> bool:
    dx, dy = then[0] - cell[0], then[1] - cell[1]
    return (dx, dy) != (0, 0) and dx * move[1] == dy * move[0] and dx * move[0] + dy * move[1] < 0


def route(
    path: list[Cell],
    last: dict[Cell, int],
    length: int,
    width: int,
    is_goal: Callable[[Cell], bool],
    then: Cell | None,
) -> list[Cell] | None:
    # The head never enters a cell held by the body, nor the cell the tail is leaving
    # on the same step. A snake cannot turn back on itself, so among the shortest routes
    # the head should not arrive facing away from the next stop; fewer turns break ties.
    now, head = len(path) - 1, path[-1]
    origin = (head, (head[0] - path[-2][0], head[1] - path[-2][1]))
    level = {head: 0}
    best: dict[tuple[Cell, Cell], tuple[int, tuple[Cell, Cell] | None]] = {origin: (0, None)}
    frontier = [origin]
    depth = 0
    while frontier:
        depth += 1
        reached: dict[tuple[Cell, Cell], tuple[int, tuple[Cell, Cell] | None]] = {}
        for state in frontier:
            (col, row), facing = state
            for move in MOVES:
                cell = (col + move[0], row + move[1])
                if cell not in level:
                    if not is_goal(cell):
                        visited = last.get(cell)
                        if not inside(cell, width) or (visited is not None and now + depth - visited <= length):
                            continue
                    level[cell] = depth
                if level[cell] != depth:
                    continue
                score = best[state][0] + (move != facing)
                if (cell, move) not in reached or score < reached[(cell, move)][0]:
                    reached[(cell, move)] = (score, state)
        best.update(reached)
        goals = [state for state in reached if is_goal(state[0])]
        if goals:
            state: tuple[Cell, Cell] | None = min(
                goals, key=lambda key: (then is not None and behind(key[0], key[1], then), reached[key][0])
            )
            steps = []
            while state and state != origin:
                steps.append(state[0])
                state = best[state][1]
            return steps[::-1]
        frontier = list(reached)
    return None


def edge(cell: Cell, width: int, ahead: int = 0) -> Cell:
    distance, (dx, dy) = way_out(cell, width)
    return (cell[0] + dx * (distance + ahead), cell[1] + dy * (distance + ahead))


def follow(order: list[Cell], width: int) -> Run | None:
    def gone(cell: Cell) -> bool:
        return not inside(cell, width) and cell[1] <= ROWS + 1

    path = [edge(order[0], width, ahead) for ahead in reversed(range(START_LENGTH))]
    last: dict[Cell, int] = {}
    left = list(order)
    food = set(order)
    eaten: dict[Cell, int] = {}
    grown: list[int] = []
    while left:
        # The next stop is the first day left on the tour that the head can reach
        # without shutting itself in: after eating it, a way off screen must remain.
        for index, target in enumerate(left):
            then = left[index + 1] if index + 1 < len(left) else edge(target, width)
            steps = route(path, last, START_LENGTH + len(grown), width, lambda cell: cell == target, then)
            if steps is None:
                continue
            trial, seen = path[:], dict(last)
            for cell in steps:
                trial.append(cell)
                seen[cell] = len(trial) - 1
                if cell in food:
                    break
            if route(trial, seen, START_LENGTH + len(grown) + 1, width, gone, None) is not None:
                path, last = trial, seen
                left.remove(path[-1])
                food.remove(path[-1])
                eaten[path[-1]] = len(path) - 1
                # The snake grows one segment for every day with contributions it eats.
                grown.append(len(path) - 1)
                break
        else:
            return None
    length = START_LENGTH + len(grown)
    steps = route(path, last, length, width, gone, None)
    if steps is None:
        return None
    path.extend(steps)
    (x0, y0), (x1, y1) = path[-2], path[-1]
    path.extend((x1 + (x1 - x0) * i, y1 + (y1 - y0) * i) for i in range(1, length))
    return Run(path, START_LENGTH - 1, eaten, grown)


def plan_run(grid: Grid) -> Run:
    width = len(grid)
    food = [(col, row) for col, column in enumerate(grid) for row, level in enumerate(column) if level]
    runs = [run for order in tours(food, width) for run in (follow(order, width), follow(order[::-1], width)) if run]
    # The column sweep never meets its own body, so it is always a valid run.
    return min([*runs, sweep(grid)], key=lambda run: run.end)


def plan_rows(grid: Grid) -> list[int]:
    # The head only moves right and crosses each week in one vertical run, so it
    # never re-enters a cell and can never run into its own body.
    # rows[c] is where the head enters week c; rows[c + 1] is where it leaves it.
    best: list[tuple[int, int] | None] = [(0, abs(row - MIDDLE_ROW)) for row in range(ROWS)]
    came_from: list[list[int]] = []
    for column in grid:
        food = [row for row, level in enumerate(column) if level]
        scores: list[tuple[int, int] | None] = []
        links: list[int] = []
        for leave in range(ROWS):
            pick: tuple[tuple[int, int], int] | None = None
            for enter, score in enumerate(best):
                if score is None:
                    continue
                if food and not (min(enter, leave) <= food[0] and max(enter, leave) >= food[-1]):
                    continue
                total = (score[0] + abs(leave - enter), score[1] + abs(leave - MIDDLE_ROW))
                if pick is None or total < pick[0]:
                    pick = (total, enter)
            scores.append(pick[0] if pick else None)
            links.append(pick[1] if pick else -1)
        best = scores
        came_from.append(links)
    feasible = {row: score for row, score in enumerate(best) if score is not None}
    row = min(feasible, key=feasible.__getitem__)
    rows = [row]
    for links in reversed(came_from):
        row = links[row]
        rows.append(row)
    rows.reverse()
    return rows


def sweep(grid: Grid) -> Run:
    rows = plan_rows(grid)
    path: list[Cell] = [(x, rows[0]) for x in range(-(START_LENGTH + 1), 0)]
    for col, (enter, leave) in enumerate(zip(rows, rows[1:])):
        step = 1 if leave >= enter else -1
        path.extend((col, row) for row in range(enter, leave + step, step))
    food = {(col, row) for col, column in enumerate(grid) for row, level in enumerate(column) if level}
    start = START_LENGTH - 1
    eaten: dict[Cell, int] = {}
    grown: list[int] = []
    for step_index in range(start + 1, len(path)):
        if path[step_index] in food:
            eaten[path[step_index]] = step_index
            # The snake grows one segment for every day with contributions it eats.
            grown.append(step_index)
    path.extend((len(grid) + i, rows[-1]) for i in range(START_LENGTH + len(grown) + 1))
    return Run(path, start, eaten, grown)


def fmt(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def render(grid: Grid, run: Run, theme: Theme) -> str:
    steps = run.end - run.start
    duration = steps * STEP_MS

    def pct(step_index: int) -> str:
        return fmt((step_index - run.start) * 100 / steps) + "%"

    def heading(index: int) -> Cell:
        (x0, y0), (x1, y1) = run.path[index], run.path[index + 1]
        return (x1 - x0, y1 - y0)

    colors = "".join(f"--c{i}:{color};" for i, color in enumerate(theme.levels))
    css = [
        f":root{{--cs:{theme.snake};--cb:{theme.border};{colors}}}",
        ".c{fill:var(--c0);stroke:var(--cb);stroke-width:1px;shape-rendering:geometricPrecision}",
        *(f".l{i}{{fill:var(--c{i})}}" for i in range(1, len(theme.levels))),
        f".s{{fill:var(--cs);shape-rendering:geometricPrecision;transform:translate({-2 * CELL}px,0);"
        f"animation:p {duration}ms linear infinite}}",
    ]

    frames = []
    for t in range(run.start, run.end + 1):
        if run.start < t < run.end and heading(t - 1) == heading(t):
            continue
        x, y = run.path[t]
        frames.append(f"{pct(t)}{{transform:translate({x * CELL}px,{y * CELL}px)}}")
    css.append(f"@keyframes p{{{''.join(frames)}}}")

    dots = []
    index = 0
    for col, column in enumerate(grid):
        for row, level in enumerate(column):
            if level is None:
                continue
            classes = "c"
            if level:
                index += 1
                classes += f" l{level} e{index}"
                css.append(
                    f"@keyframes e{index}{{0%{{fill:var(--c{level})}}"
                    f"{pct(run.eaten[(col, row)])},100%{{fill:var(--c0)}}}}"
                    f".e{index}{{animation:e{index} {duration}ms step-end infinite}}"
                )
            dots.append(
                f'<rect class="{classes}" x="{col * CELL + (CELL - DOT) // 2}" '
                f'y="{row * CELL + (CELL - DOT) // 2}" width="{DOT}" height="{DOT}" rx="2"/>'
            )

    # The progress bar fills left to right in eating order, one equal slice per eaten
    # day in that day's level color; consecutive days of the same level share a block.
    blocks: list[tuple[int, list[int]]] = []
    for cell, eaten_at in sorted(run.eaten.items(), key=lambda item: item[1]):
        level = grid[cell[0]][cell[1]] or 0
        if blocks and blocks[-1][0] == level:
            blocks[-1][1].append(eaten_at)
        else:
            blocks.append((level, [eaten_at]))
    bar = []
    if blocks:
        unit = len(grid) * CELL / len(run.eaten)
        filled = 0
        css.append(f".u{{transform:scale(0,1);animation:none {duration}ms step-end infinite}}")
        for i, (level, times) in enumerate(blocks):
            x = fmt(filled * unit)
            stops = "".join(
                f"{pct(t)}{{transform:scale({fmt((n + 1) / len(times))},1)}}" for n, t in enumerate(times)
            )
            css.append(
                f"@keyframes u{i}{{0%{{transform:scale(0,1)}}{stops}100%{{transform:scale(1,1)}}}}"
                f".u{i}{{fill:var(--c{level});transform-origin:{x}px 0;animation-name:u{i}}}"
            )
            bar.append(
                f'<rect class="u u{i}" x="{x}" y="{(ROWS + 2) * CELL}" '
                f'width="{fmt(len(times) * unit + 0.6)}" height="{DOT}"/>'
            )
            filled += len(times)

    segments = []
    for k in reversed(range(run.length)):
        delay = k * STEP_MS - duration if k else 0
        if k < START_LENGTH:
            css.append(f".s{k}{{animation-delay:{delay}ms}}")
        else:
            css.append(
                f"@keyframes g{k}{{0%{{opacity:0}}{pct(run.grown[k - START_LENGTH])},100%{{opacity:1}}}}"
                f".s{k}{{opacity:0;animation:p {duration}ms linear {delay}ms infinite,"
                f"g{k} {duration}ms step-end infinite}}"
            )
        size = 14 if k == 0 else 12 - 4 * (k - 1) / max(run.length - 2, 1)
        offset = fmt((CELL - size) / 2)
        segments.append(
            f'<rect class="s s{k}" x="{offset}" y="{offset}" width="{fmt(size)}" '
            f'height="{fmt(size)}" rx="{fmt(size * 0.3)}"/>'
        )

    css.append("@media (prefers-reduced-motion:reduce){*{animation:none!important}.s{display:none}}")
    width = (len(grid) + 2) * CELL
    height = (ROWS + 5) * CELL
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-CELL} {-2 * CELL} {width} {height}" '
        f'width="{width}" height="{height}"><style>{"".join(css)}</style>'
        f'{"".join(dots)}{"".join(bar)}{"".join(segments)}</svg>'
    )


def main() -> None:
    login, out_dir = sys.argv[1], Path(sys.argv[2])
    grid = fetch_calendar(login, os.environ["GITHUB_TOKEN"])
    run = plan_run(grid)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, theme in THEMES.items():
        (out_dir / f"snake-{name}.svg").write_text(render(grid, run, theme), encoding="utf-8")


if __name__ == "__main__":
    main()
