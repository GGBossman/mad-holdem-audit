"""Mad Holdem indexer and read API.

A package rather than loose modules so `import services.indexer.decode` works from anywhere —
the gate's self-test copies the repo to a scratch directory and runs proofs there, and a bare
`import decode` only resolves when the current directory happens to be on sys.path.
"""
