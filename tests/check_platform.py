"""Run in the adapter test environment and pipe stdout to the platform's interpreter."""
import asyncio
import sys

from support import Site, BODY, PATH


async def main():
    async with Site().client() as client:
        response = await client.post(PATH, json=BODY)
        response.raise_for_status()
        sys.stdout.buffer.write(response.content)


if __name__ == "__main__":
    asyncio.run(main())
