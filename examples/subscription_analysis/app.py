"""Serve the analyst with the built-in chat interface."""

from churn import agent

from lovia.web import create_app, serve

if __name__ == "__main__":
    serve(create_app(agent, db_path="tmp/analyst.db"))
