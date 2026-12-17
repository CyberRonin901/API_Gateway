## AI Copilot for API Gateway

### Refer to the ./TODO.md for the plan of the project

##  Things to consider
- Skip any unit test file creation or checking existing unit tests. All testing of code should be done by you for that chat / request.

- AI Copilpt is in same docker network with rest of requirements / services and the api gateway

- Only implement the particular Phase from ./TODO.md that is requested.

- Ask clarification if complete context is not provided or options on how to implement something.

- After the implementation is done check if the code generated is correct and find potential bugs and resolve them.

- List all the files that were changed / created and a short description of what was created / changed.

- Do not check outside this folder i.e. the Backend folder unless mentioned.

- Keep the code simple and easy to understand.

- I am building an MVP so do not try to make it production grade, keep the implementation simple without using any advanced or clever techniques

## Remove AI-generated slop

- Extra comments that are unnecessary or inconsistent with local style
- Defensive checks or try/catch blocks that are abnormal for trusted code paths
- Casts to `any` used only to bypass type issues
- Deeply nested code that should be simplified with early returns
- Other patterns inconsistent with the file and surrounding codebase

## Guardrails

- Keep behavior unchanged unless fixing a clear bug.
- Prefer minimal, focused edits over broad rewrites.