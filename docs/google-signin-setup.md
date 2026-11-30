# Turn on Google sign-in (about 15 minutes)

Do these steps once. Until step 9, Lectio hides every sign-in screen and works exactly as it does today. Joining a class never needs an account.

Your Supabase project reference is `bzeeemoluezjdypvztwe`.

## Part A: Google Cloud Console

1. Open https://console.cloud.google.com/ and sign in. Pick a project at the top, or choose New Project and call it `Lectio`.
2. Open https://console.cloud.google.com/auth/overview (Google Auth Platform) and choose Get started if it asks.
   - App name: `Lectio`
   - User support email: your email
   - Audience: External
   - Contact email: your email
   - Tick the agreement and choose Create.
3. Open https://console.cloud.google.com/auth/clients and choose Create client.
   - Application type: Web application
   - Name: `Lectio web`
   - Authorised JavaScript origins: leave empty.
   - Authorised redirect URIs, add exactly this one:
     `https://bzeeemoluezjdypvztwe.supabase.co/auth/v1/callback`
   - Choose Create. Copy the Client ID and the Client secret. Keep them private. Do not paste them in chat.
4. Open https://console.cloud.google.com/auth/audience. While the app is in Testing, only people you add under Test users can sign in. Either add your own Google account and your editors, or choose Publish app so any Google account can sign in. Basic sign-in needs no Google review.

## Part B: Supabase dashboard

5. Open https://supabase.com/dashboard/project/bzeeemoluezjdypvztwe/auth/providers , choose Google, switch Enable Sign in with Google on, paste the Client ID and Client secret, and choose Save. Leave "Skip nonce checks" off.
6. Open https://supabase.com/dashboard/project/bzeeemoluezjdypvztwe/auth/url-configuration and set:
   - Site URL: `https://lectio-ng.vercel.app`
   - Redirect URLs, add all of these, one per line:
     - `https://lectio-ng.vercel.app/**`
     - `https://lectio-eight-beta.vercel.app/**`
     - `https://lectio-web.onrender.com/**`
     - `http://localhost:8080/**` (only if you test on your own computer)
   - Choose Save changes.
7. Optional, open https://supabase.com/dashboard/project/bzeeemoluezjdypvztwe/auth/providers and check that Email is switched off if you do not want email sign-ups. Lectio only uses Google.

## Part C: Render (after the new code is pushed and live)

8. Open the `lectio-api` service on https://dashboard.render.com/ , choose Environment, and check that these exist. They should already.
   - `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` (already set for file storage)
   - `CORS_ORIGINS` includes the three website addresses above (already done)
9. Add `LECTIO_AUTH_GOOGLE` with the value `1`, and save. Render restarts the service. Leave the role settings alone: owners and editors keep their roles for 30 days after sign-in is on.

## Part D: Test it

10. Open https://lectio-ng.vercel.app on a phone. Open a class, answer one practice question, and look for the "Save your progress" card. Choose Sign in with Google.
11. You should come back to Lectio signed in. Open Account and check that your phone is in the list.
12. Open Lectio in a different browser, choose Restore my classes, sign in with the same Google account, and check that the class and your answer come back.

If something goes wrong:
- "redirect_uri_mismatch" from Google: the URI in step 3 does not match character for character.
- Supabase shows "requested path is invalid": the website address is missing from step 6.
- To switch sign-in off again, set `LECTIO_AUTH_GOOGLE` to `0`. The screens hide and nothing else changes.
