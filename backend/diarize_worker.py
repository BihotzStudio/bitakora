"""Runs speakers._diarize in its own process: python diarize_worker.py <samples.npy> <result.pickle>.

A separate script (not multiprocessing) so the child imports only what diarization needs: with multiprocessing
the child re-imported server.py, building the store, the detector and its threads inside every diarization."""
import pickle
import sys

import numpy as np

import speakers

if __name__ == "__main__":
    samples = np.load(sys.argv[1])
    turns, voices = speakers._diarize(samples)
    with open(sys.argv[2], "wb") as f:
        pickle.dump((turns, voices), f)
