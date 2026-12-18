"""Interactive fallback for clients that cannot display MCP elicitation forms."""
from backend import endpoint
from trust import inspect, save_approved


def review():
    url = endpoint()
    details, _ = inspect(url)
    for key, value in details.items():
        print(f"{key}: {value}")
    response = input("To trust this certificate for this endpoint, enter its SHA-256 fingerprint: ")
    if response.strip().upper() != details["sha256"]:
        raise SystemExit("Approval cancelled.")
    save_approved(url, details["sha256"])
    print("Certificate approved for this plugin profile.")


if __name__ == "__main__":
    review()
