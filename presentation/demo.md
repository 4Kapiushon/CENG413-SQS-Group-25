# Class demo: Campus Library App (about 5 minutes)

The demo follows the course sentence: create a project, write a requirement and a test, put it in a sprint, run the test, fail one step, show the board change. Button labels in the tracker may differ slightly from the wording below, so rehearse once and adjust.

## Names to type (agree on these beforehand)
- **Project:** Campus Library App
- **Epic:** Borrowing books
- **Sprint:** Sprint 1
- **Requirement:** Student can borrow an available book
- **Acceptance criterion:** After borrowing, the book shows as "Borrowed" and the student's loan count goes up by 1.
- **Test case:** Borrow an available book
- **Steps:** (1) Log in as a student, (2) click Borrow on an available book, (3) check that the book now shows "Borrowed"
- **Tester name:** Oğuzhan
- **Failure note on step 3:** Book still shows Available after borrowing.

## Before class (10 minutes early)
1. Check `/healthz`, then Ctrl+F5 on `/tracker`.
2. Pre-log in three windows: normal as the PM account, private window as the BA account, second browser as the first QA account. Each person types their own password. Keep the second QA account as a spare.
3. Put a small PNG (under 2 MiB) on the desktop, for example a screenshot of a "Borrowed" error.

## The demo

**1. Create the project (Arsalan, PM, 0:00 to 1:00)**
- Create the project **Campus Library App**.
- Add the members: the BA account as BA, and both QA accounts as QA.
- Say: "The PM creates the project and decides who has which role. Each role has different permissions."
- Create the epic **Borrowing books** and the sprint **Sprint 1**. Say: "The epic groups related requirements, and the sprint is a time-boxed work period."

**2. Write the requirement (Mohammad, BA, 1:00 to 1:45)**
- Open the epic and add the requirement with the acceptance criterion above.
- Say: "The business analyst turns a need into a requirement with a clear, testable criterion. The tracker shows it as *waiting for tests*, because no test exists yet."

**3. Plan the sprint (Arsalan, PM, 1:45 to 2:15)**
- Add the requirement to **Sprint 1**.
- Say: "Only the PM plans sprints. The requirement is now part of the work for this sprint."

**4. Write the test (Oğuzhan, QA, 2:15 to 3:00)**
- Create the test case **Borrow an available book** for that requirement and add the three steps.
- Say: "QA turns the acceptance criterion into steps anyone can repeat."

**5. Run the test and fail a step (Oğuzhan, QA, 3:00 to 4:00)**
- Start a run as **Oğuzhan**. Say: "A run copies the steps at the moment it starts, so later edits do not change old results."
- Mark step 1 **passed**, step 2 **passed**, step 3 **failed** with the failure note.
- Attach the PNG to step 3. Say: "Evidence can only be attached by QA, on the latest run, and only PNG, JPEG or PDF up to 2 MiB."

**6. Show the board change (Arsalan, PM, 4:00 to 4:45)**
- Open the **Sprints** tab: the requirement shows as **failed**. Then the **Overview** tab: the donut and bars have changed.
- Say: "One failed step failed the test, and a failed test fails the requirement. Nobody typed that status. The server computes it from the results, so it cannot be wrong or out of date."

**7. Fix and verify (Oğuzhan, QA, 4:45 to 5:15, optional)**
- Start a new run with all three steps passed.
- Say: "The newest run decides. All steps passed, so the test passed, and all tests passed, so the requirement is **verified**."

## If the professor interrupts
- **"Can a QA delete a requirement?"** "No, the server answers 403. A BA or PM can."
- **"Where are the screenshots stored?"** "In Postgres, because a container's disk is wiped on every redeploy. With more time we would use object storage."
- **"Is it secure?"** "Passwords are hashed with scrypt, the session cookie is HTTPS-only, and every change needs a CSRF token. VibeHub scans every build."
- **"Why does VibeHub show commit 0c3200e?"** "That is the latest commit on main. Release 20261217.2 is live and the scans show 0 findings."

## If something goes wrong
- **Error banner or a slow page:** one Ctrl+F5, then continue. The banner is the app's visible error handling.
- **Project setup drags:** switch to **Online Bookshop** and continue from the requirement step.
- **A login fails:** use the second QA account as the QA. The PM login must be checked before class.

## Rules for the live demo
- Each person speaks only for their own role.
- Do not open the VibeHub page unless asked.
- Use only the new names above, not the old data, so nothing stale appears.
- After class, ask the PM to archive Campus Library App so only Online Bookshop stays on show.
