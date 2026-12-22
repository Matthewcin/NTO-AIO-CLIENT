from setuptools import setup

setup(
    name="aio-nto-client",
    version="1.0.0",
    description="VirusAIO Checker + Local UI + Integrated VirusTLS V3",
    python_requires=">=3.10",
    py_modules=[
        "aio_ui",
        "notices_store",
        "proxies_menu",
        "proxy_checker",
        "remote_loader",
        "runner_live",
        "settings_store",
        "svb_logger",
        "TLS",
        "tls_manager",
        "ui_views",
    ],
    install_requires=[
        "Flask",
        "prompt_toolkit",
        "pyfiglet",
        "requests",
        "rich",
        "tls-client",
    ],
    entry_points={
        "console_scripts": [
            "aio-ui=aio_ui:run_aio",
        ],
    },
)
