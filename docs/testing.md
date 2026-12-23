# Testing

    pip install -r requirements-dev.txt
    python -m pytest

There are unit tests, engine tests with a fake broker and a breakable network, HTTP tests including
killing the server process, random failure runs, and the EA source compiled with g++ against a fake
MT5 api (skipped on Windows or without g++).

## Bugs found so far (fixed)

* max volume could end up off the lot step
* deleting the EA journal could repeat an order
* positions older than 30 days dropped out of reconciliation
* failing close flooded the order table and notifications
* Windows: no timezone data, and two servers could share a port
* junk requests without the secret were written to the db
* status page columns unreadable

## Still to do

* run the EA on a demo account (it compiles in MetaEditor with 0 errors, 0 warnings)
* real broker symbol specs (spread betting gold especially)
* compile the Pine adapter, test real alerts from the indicators
* try it on a real Windows VPS (tests already pass on Windows in CI)
* long soak test, load test
