"""Python 3.9+. Compare simultaneous work and result order without external APIs."""
import asyncio


async def experiment(limit):
    slots = asyncio.Semaphore(limit)
    active = peak = 0
    finished = []
    ready = asyncio.Event()

    async def lookup(i):
        nonlocal active, peak
        async with slots:
            active += 1
            peak = max(peak, active)
            try:
                if limit > 1 and i == 0:
                    await asyncio.wait_for(ready.wait(), timeout=2)
                if i == 1:
                    ready.set()
                await asyncio.sleep(0)
                finished.append(i)
                return i
            finally:
                active -= 1

    results = await asyncio.gather(*(lookup(i) for i in range(4)))
    print("limit", limit, "peak", peak, "finished", finished, "results", results)
    assert peak == limit and active == 0
    assert results == list(range(4))
    if limit == 2:
        assert finished.index(1) < finished.index(0)


async def main():
    await experiment(1)
    await experiment(2)


if __name__ == "__main__":
    asyncio.run(main())
