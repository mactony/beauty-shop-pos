# Points and promotions engine check

`pos/services/engine.py` is the pricing, promotions and points engine used by the till.
This script runs the 73 worked examples from the requirements (Appendix D) and thousands of
random sales, and checks that no sale, reward, points discount or refund ever goes below cost.

Run it (Command Prompt / Terminal, in the project folder):

    python engine_check/test_engine_rules.py

Run it again after any change to the engine.
