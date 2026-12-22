"""Give the built-in assistant the analyst's lookup tool."""

from churn import cancellations

from lovia.web import default_app, serve

if __name__ == "__main__":
    serve(default_app(customize=lambda a: a.clone(tools=[*a.tools, cancellations])))
