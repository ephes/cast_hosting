"""Read by gunicorn when it starts in this directory. Everything else comes from the command line."""

worker_class = "sharedparent.files.FileWorker"  # sends files without keeping a thread
