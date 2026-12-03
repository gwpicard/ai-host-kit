"""Answer a prepared Build Kit health request with a fresh, read-only observation."""
from tool_request import answer, main

if __name__ == '__main__':
    main('health')
