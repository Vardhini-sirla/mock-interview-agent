"""Story 0 sanity check: confirm env vars load and LiveKit credentials are valid."""

import os
import sys

from dotenv import load_dotenv
from livekit import api

REQUIRED_KEYS = [
    "LIVEKIT_URL",
    "LIVEKIT_API_KEY",
    "LIVEKIT_API_SECRET",
    "TAVUS_API_KEY",
    "OPENAI_API_KEY",
]


def main() -> None:
    load_dotenv()

    missing = [key for key in REQUIRED_KEYS if not os.environ.get(key)]
    if missing:
        print("Missing environment variables:")
        for key in missing:
            print(f"  - {key}")
        sys.exit(1)

    print("All required environment variables are present.")

    try:
        token = (
            api.AccessToken(
                os.environ["LIVEKIT_API_KEY"],
                os.environ["LIVEKIT_API_SECRET"],
            )
            .with_identity("story-0-sanity-check")
            .with_name("Story 0 Sanity Check")
            .with_grants(api.VideoGrants(room_join=True, room="story-0-test-room"))
            .to_jwt()
        )
    except Exception as exc:
        print(f"Failed to generate LiveKit access token: {exc}")
        sys.exit(1)

    print(f"Generated LiveKit access token (first 20 chars): {token[:20]}...")
    print("Story 0 complete. Ready for Story 1.")


if __name__ == "__main__":
    main()
