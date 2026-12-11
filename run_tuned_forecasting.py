"""Run the separately versioned live-DuckDB BVAR tuning experiment."""
import os

# Windows workers must not each allocate a full BLAS thread pool.
os.environ['OPENBLAS_NUM_THREADS'] = '1'
os.environ['OMP_NUM_THREADS'] = '1'
os.environ['MKL_NUM_THREADS'] = '1'

from src.forecasting.tuning_run import main

if __name__ == '__main__':
    main()
