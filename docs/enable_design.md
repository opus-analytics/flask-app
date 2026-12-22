# Enable: design and API contract

## Roles
- `Enable` (subscription string): company admin. Manages contributors, sees the company hierarchy. Takes no assessments.
- `Enable-Contributor`: `subscription.owner` = admin email. Takes assessments.
- Manager / 360 reviewer: no account. Single-use email link only.
- `Enable-Admin` and `Enable-Manager` (front end only, unused) are removed.
- Contributor count = active `Enable-Contributor` rows owned by the admin. No limit yet.

## Database (additive; `enable/migrations/001_enable.sql`, TiDB/MySQL compatible, no procedures)
- `ALTER TABLE subscription MODIFY owner VARCHAR(255)` (keep existing charset).
- `enable_members(user_email VARCHAR(255) PK, owner_email, department, manager_name, manager_email, invite_token_hash CHAR(64) NULL, invite_expires_at, activated_at, created_at)`; index owner_email.
- `enable_assessments(id PK AI, user_email, owner_email, job_function_id, job_title_id, years_experience DECIMAL(4,1), ratings JSON, score DECIMAL(5,2), created_at, updated_at)`; index user_email, owner_email.
- `enable_assessment_history(id, assessment_id, kind ('self','reassess','endpoint'), ratings JSON NULL, score DECIMAL(5,2), note TEXT, created_at)`.
- `enable_reviews(id, assessment_id, kind ('manager','360'), reviewer_email, token_hash CHAR(64) UNIQUE, expires_at, submitted_at NULL, ratings JSON NULL, score DECIMAL(5,2) NULL, comment TEXT NULL, created_at)`.

## Scoring (server only, `enable/scoring.py`)
Rating 0 = N/A and excluded; 1..5 -> 25, 50, 75, 85, 100. score = mean x factor(months), cap 100, 2 decimals. months = round(years x 12).
factor: <24: 0.5; <36: 0.75; <48: 0.9; <72: 1.0; <84: 0.95; <96: 0.9; <108: 0.8; <120: 0.75; else 0.65.
At least one rating > 0 is required. No banding. The client never sends a score.

## Security rules
- Every query parameterised. Identity comes from the JWT only, never from the body.
- Admin endpoints need an active `Enable` subscription; contributor endpoints an active `Enable-Contributor`. 403 otherwise (pattern: `riddlex/auth.py`).
- An admin only reads rows with `owner_email` = own email; a contributor only rows with `user_email` = own email. Other ids return 404.
- Tokens: `secrets.token_urlsafe(32)`, store SHA-256 only, single use (atomic `UPDATE ... WHERE submitted_at IS NULL`), invite 7 days, review 14 days. Rate limit public endpoints.
- Never email or return a password. Escape all user text in emails. Links use the FRONTEND_ORIGIN setting.
- Adding an email that is an active contributor of another owner, or is itself an `Enable` admin: 409. An existing account keeps its password and gets a notice email instead of an invite.
- Deactivating sets the contributor subscription to 'Terminated'; data is kept.
- Uploaded files are parsed in memory and never written to disk or logged.

## API (blueprint `enable/`, prefix `/api/enable`, errors `{"message": str}`)
Types:
- Skill = {id:int, title, descr, isCore:bool}
- Rating = {id:int, isCore:bool, rating:0..5}  (responses add title)
- Contributor = {email, fullName, department, managerName, managerEmail, status:'invited'|'active'|'inactive', assessmentCount:int, latestScore:number|null}
- Review = {id, kind, reviewerEmail, status:'pending'|'submitted'|'expired', score:number|null, comment, createdAt, submittedAt}
- Assessment = {id, jobFunctionId, jobFunction, jobTitleId, jobTitle, yearsExperience, score, ratings:[Rating], createdAt, updatedAt}

Admin:
- GET /admin/contributors -> {count, contributors:[Contributor]}  (count = active + invited)
- POST /admin/contributors {email, fullName, department, managerName, managerEmail} -> 201 {contributor, emailSent}
- PATCH /admin/contributors/<email> {fullName?, department?, managerName?, managerEmail?} -> {contributor}
- DELETE /admin/contributors/<email> -> {message}
- POST /admin/contributors/<email>/resend-invite -> {emailSent}
- GET /admin/overview -> {totals:{contributors, active, assessed, averageScore, pendingReviews}, departments:[{name, contributors, assessed, averageScore, managers:[{email, name, contributors:[Contributor]}]}], skillGaps:[{title, averagePercent, responses}]}
- GET /admin/contributors/<email>/assessments -> {contributor, assessments:[Assessment + {reviews:[Review]}]}

Invite (public):
- GET /invite/<token> -> {email, fullName}
- POST /invite/<token> {password (min 8)} -> {message}; sets password, verification_status 'Verified', activated_at.

Catalog (contributor):
- GET /catalog/job-functions -> [{id, title, descr}]
- GET /catalog/job-titles?jobFunctionId= -> [{id, title}]
- GET /catalog/skills?jobFunctionId=&jobTitleId= -> [Skill]

Assessments (contributor):
- GET /assessments -> [Assessment]
- POST /assessments {jobFunctionId, jobTitleId, yearsExperience, ratings:[Rating]} -> 201 Assessment
- GET /assessments/<id> -> Assessment + {history:[{kind, score, note, createdAt}], reviews:[Review]}
- PUT /assessments/<id> {yearsExperience, ratings} -> Assessment  (reassess; appends history)
- POST /assessments/<id>/endpoints multipart: file? (pdf/docx, max 5 MB), jobDescription? (at least one) -> {score, summary}  (existing AI analysis; history kind 'endpoint'; does not overwrite the self score)
- POST /assessments/<id>/share {email} -> 201 {review, emailSent}  (kind 'manager')
- POST /assessments/<id>/360 {emails:[1..10]} -> 201 {reviews, emailsSent}

Review (public):
- GET /review/<token> -> {contributorName, jobTitle, kind, skills:[{id, isCore, title, descr, selfRating}]}
- POST /review/<token> {ratings:[Rating], comment?} -> {message}

## Front end
- `/user/enable/contributors`, `/user/enable/dashboard` (admin, sidebar case "Enable").
- Existing contributor pages keep their URLs. Share, add-endpoints and 360 pages get an assessment drop-down.
- Public `/enable/invite/:token`, `/enable/review/:token` (outside `/user`).
- Email links: `{FRONTEND_ORIGIN}/enable/invite/<token>` and `/enable/review/<token>`.
- Route guard: Enable pages redirect to `/user` without the matching subscription string.
- RTK Query in `src/store/apis/enableApi.ts`, types in `enableTypes.ts`, paths in `routes.ts` under `routes.enable`.
