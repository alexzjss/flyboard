def pytest_configure(config):
    config.addinivalue_line("markers", "slow: local-model or hardware benchmark")
