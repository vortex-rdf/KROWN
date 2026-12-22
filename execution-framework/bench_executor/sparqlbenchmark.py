#!/usr/bin/env python3

"""
SparqlBenchmark measures the SPARQL query performance of one engine on one
dataset with the standalone RDF benchmark runner
(https://github.com/vortex-rdf/benchmarks).

The runner starts the engine in Docker, sends the queries over HTTP, and
records latency, memory and outcome per query. This class only calls its
command line tools, so the runner's measurements are the same with and without
KROWN. The runner is not a Python dependency: the environment variable
`SPARQL_BENCH_HOME` points to its checkout, which has its own virtual
environment in `.venv`.

A scenario has three steps: `prepare` (dataset, queries, input files), `build`
(the engine's own store) and `run` (the queries). Engine failures, such as
running out of memory, are results: they are recorded in `failed.json` and the
step succeeds.
"""

import json
import os
import shutil
import subprocess
from collections import deque
from typing import Dict, List
from bench_executor.logger import Logger

HOME_VARIABLE = 'SPARQL_BENCH_HOME'
DATASETS_FILE = os.path.join('tools', 'paper-datasets.json')


class SparqlBenchmark():
    """Benchmark the queries of one engine on one dataset."""

    def __init__(self, data_path: str, config_path: str, directory: str,
                 verbose: bool):
        """Creates an instance of the SparqlBenchmark class.

        Parameters
        ----------
        data_path : str
            Path to the data directory of the case.
        config_path : str
            Path to the config directory of the case.
        directory : str
            Path to the directory to store logs.
        verbose : bool
            Enable verbose logs.
        """
        self._data_path = os.path.abspath(data_path)
        self._stores = os.path.join(self._data_path, 'sparqlbenchmark',
                                    'stores')
        self._home = os.path.abspath(os.environ.get(HOME_VARIABLE, ''))
        self._logger = Logger(__name__, directory, verbose)

    def initialization(self) -> bool:
        """Check if the runner is installed.

        Returns
        -------
        success : bool
            Whether the runner was found or not.
        """
        if os.environ.get(HOME_VARIABLE) \
                and os.path.isfile(os.path.join(self._home, DATASETS_FILE)) \
                and os.path.isdir(os.path.join(self._home, '.venv', 'bin')):
            return True

        self._logger.error(f'Set {HOME_VARIABLE} to a checkout of the RDF '
                           'benchmark runner with a virtual environment in '
                           '.venv')
        return False

    def _execute(self, command: List[str],
                 environment: Dict[str, str] = {}) -> bool:
        """Execute a command of the runner in its own virtual environment.

        Parameters
        ----------
        command : list
            The command and its arguments.
        environment : dict
            Extra environment variables.

        Returns
        -------
        success : bool
            Whether the command exited with status code 0 or not.
        """
        venv = os.path.join(self._home, '.venv')
        env = {**os.environ, **environment, 'VIRTUAL_ENV': venv,
               'PATH': os.path.join(venv, 'bin') + os.pathsep +
               os.environ['PATH']}
        env.pop('PYTHONPATH', None)
        self._logger.debug(f'Executing: {" ".join(command)}')
        last_lines: deque = deque(maxlen=20)
        with subprocess.Popen(command, cwd=self._home, env=env, text=True,
                              errors='replace', stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT) as process:
            for line in process.stdout or []:
                self._logger.debug(line.rstrip())
                last_lines.append(line.rstrip())

        if process.returncode != 0:
            self._logger.error(f'"{" ".join(command)}" failed with status '
                               f'code {process.returncode}:\n' +
                               '\n'.join(last_lines))
        return process.returncode == 0

    def _campaign(self, dataset: str, engine: str, results_file: str,
                  environment: Dict[str, str] = {}) -> bool:
        """Execute the runner for one engine on one dataset.

        Parameters
        ----------
        dataset : str
            Name of the dataset in the runner's dataset table.
        engine : str
            Identifier of the engine in the runner.
        results_file : str
            Name of the results directory in the shared data directory.
        environment : dict
            Extra environment variables.

        Returns
        -------
        success : bool
            Whether the runner itself succeeded or not.
        """
        with open(os.path.join(self._home, DATASETS_FILE)) as f:
            entry = json.load(f)['datasets'][dataset]
        env = {**entry['env'], **environment,
               'OUTPUT_ROOT': os.path.join(self._data_path, 'shared'),
               'STORE_ROOT': self._stores}
        return self._execute([os.path.join('tools', 'run_campaign.sh'),
                              entry['benchmark_root'], entry['declaration'],
                              entry['manifest'], results_file, engine], env)

    def _engine_file(self, results_file: str, engine: str, name: str) -> str:
        """Path of a file the runner writes for an engine.

        Parameters
        ----------
        results_file : str
            Name of the results directory in the shared data directory.
        engine : str
            Identifier of the engine in the runner.
        name : str
            Name of the file.

        Returns
        -------
        path : str
            Path to the file.
        """
        return os.path.join(self._data_path, 'shared', results_file,
                            engine.replace('/', '-'), name)

    def _failed(self, results_file: str, engine: str) -> bool:
        """Whether the engine failed, which the runner records as a result.

        Parameters
        ----------
        results_file : str
            Name of the results directory in the shared data directory.
        engine : str
            Identifier of the engine in the runner.

        Returns
        -------
        failed : bool
            Whether the engine failed or not.
        """
        path = self._engine_file(results_file, engine, 'failed.json')
        if not os.path.exists(path):
            return False

        with open(path) as f:
            failure = json.load(f)
        self._logger.warning(f'Engine "{engine}" failed, recorded as result: '
                             f'{failure["phase"]}: {failure["error"][:500]}')
        return True

    def prepare(self, dataset: str, engine: str) -> bool:
        """Prepare the dataset, the queries and the files the engine reads.

        They are stored in the runner's checkout and shared by all scenarios.
        Everything which exists already is skipped.

        Parameters
        ----------
        dataset : str
            Name of the dataset in the runner's dataset table.
        engine : str
            Identifier of the engine in the runner.

        Returns
        -------
        success : bool
            Whether the preparation succeeded or not.
        """
        return self._execute(['python', os.path.join('tools', 'prepare.py'),
                              dataset, engine])

    def build(self, dataset: str, engine: str, results_directory: str) -> bool:
        """Build and measure the engine's own store.

        Stores and results of an earlier or interrupted run are removed first:
        every run measures its own build. Does nothing for engines which load
        the dataset into memory or read the prepared file.

        Parameters
        ----------
        dataset : str
            Name of the dataset in the runner's dataset table.
        engine : str
            Identifier of the engine in the runner.
        results_directory : str
            Name of the results directory in the shared data directory, equal
            to `results_file` of the `run` command.

        Returns
        -------
        success : bool
            Whether the store was built or its failure was recorded.
        """
        if results_directory in ('', '.', '..') \
                or os.path.basename(results_directory) != results_directory:
            self._logger.error('Results directory must be a plain name: '
                               f'"{results_directory}"')
            return False

        for path in (self._stores, os.path.join(self._data_path, 'shared',
                                                results_directory)):
            if os.path.exists(path):
                shutil.rmtree(path)

        if not self._campaign(dataset, engine, results_directory,
                              {'BUILD_ONLY': '1'}):
            return False
        # The runner continues after errors, only its files tell the outcome
        return self._failed(results_directory, engine) or os.path.isdir(
            os.path.dirname(self._engine_file(results_directory, engine, '')))

    def run(self, dataset: str, engine: str, results_file: str) -> bool:
        """Execute the queries on the engine and measure them.

        Parameters
        ----------
        dataset : str
            Name of the dataset in the runner's dataset table.
        engine : str
            Identifier of the engine in the runner.
        results_file : str
            Name of the results directory in the shared data directory. The
            executor moves it to the results of the run.

        Returns
        -------
        success : bool
            Whether the queries were measured or the engine's failure was
            recorded.
        """
        if self._failed(results_file, engine):
            return True

        if not self._campaign(dataset, engine, results_file,
                              {'DELETE_STORE_AFTER': '1'}):
            return False
        if self._failed(results_file, engine):
            return True
        if os.path.exists(self._engine_file(results_file, engine,
                                            'results.summary.json')):
            return True

        self._logger.error(f'No results for engine "{engine}", see the log')
        return False
