def pytest_addoption(parser):
    parser.addoption("--platform", choices=("browser", "windows"), default="browser",
                     help="backend for tests/contract (default: browser)")
