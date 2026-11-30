// Writes privacy.html and terms.html (used by Vercel as /privacy and /terms) and the same pages as
// privacy/index.html and terms/index.html (used by Render static, which has no clean URLs).
// Edit the text below, then run: node web/scripts/build-legal.mjs
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const EMAIL = 'goodnessengine2008@gmail.com';
const UPDATED = '30 November 2026';

const privacy = {
  slug: 'privacy',
  title: 'Privacy',
  lede: 'Lectio helps a class keep one shared record of a lecture. This page says what Lectio keeps, where it lives, who can see it and how to get rid of it.',
  body: `
<h2>Who we are</h2>
<p>Lectio is a product made by its makers, a small team of students and builders. If you have a question about your data, write to <a href="mailto:${EMAIL}">${EMAIL}</a>.</p>

<h2>What Lectio keeps</h2>
<ul>
  <li><strong>Class and course details.</strong> The class name, level, department, session, course codes and titles, and the invitation link.</li>
  <li><strong>Recordings.</strong> Audio that people in the class upload or record, and the cleaned copy Lectio makes from it.</li>
  <li><strong>Board photos.</strong> Photos of boards or slides that people add to a lesson.</li>
  <li><strong>Generated study material.</strong> The written transcript, the notes, the practice questions and any graphs or sounds made from a lesson.</li>
  <li><strong>Member display names.</strong> The name you type when you join a class. It is not checked and can be a nickname.</li>
  <li><strong>Device tokens.</strong> A private code that proves this phone or browser belongs to the class, and a random device name that lets Lectio count how many phones one account uses. Your browser's name and system, such as "Chrome on Android", is shown in your phone list.</li>
  <li><strong>Optional Google account details.</strong> Only if you choose to sign in with Google: your email address and your name. Lectio never sees your Google password.</li>
  <li><strong>Quiz and study progress.</strong> Your practice answers and which lessons you opened, saved to your account only if you signed in.</li>
</ul>
<p>You can join a class and study without an account. Signing in is a choice.</p>

<h2>Where it is kept</h2>
<ul>
  <li>The database and the stored files (recordings, photos and generated material) are on Supabase, in the European Union (Frankfurt).</li>
  <li>The Lectio service that runs the logic is hosted on Render, in Frankfurt.</li>
  <li>The website files you download to open Lectio are served by Vercel and Render. They carry no class data.</li>
  <li>To turn audio into text and to write notes and questions, Lectio sends the audio or the transcript to an artificial intelligence provider that the service is set up to use, such as Groq, when that is switched on. To read the words on a board photo, Lectio sends the photo to Google Gemini, when that is switched on. These providers process the content to return a result. Free plans of such services may allow the provider to use what is sent to improve its own products, so do not record or photograph anything private.</li>
  <li>Our hosts keep ordinary server logs, such as the time of a request, for security and to fix faults.</li>
</ul>

<h2>Recordings and clean-up</h2>
<p>Many people in a class can record the same lecture. Lectio compares the recordings and keeps only the clearest few. The others are deleted 24 hours after the choice is final, so a person can still pick a different one in that time. The recording used for the published lesson is never deleted by this clean-up.</p>

<h2>Who can see what</h2>
<ul>
  <li>People who join a class with its invitation can read that class's lessons, notes and questions. They can see the display names of other members.</li>
  <li>Class owners and editors can add and manage lessons. Owners can also see the member list, change roles, and delete lessons or the whole class.</li>
  <li>The people who run the Lectio service can reach the stored data to keep it working and to fix problems. We do not read your class for any other reason.</li>
  <li>Nobody outside the class can open a class without its invitation.</li>
</ul>

<h2>Your choices and deleting data</h2>
<ul>
  <li>A class owner can delete a lesson, or the whole class, in the app. That removes its recordings, photos and generated material from storage.</li>
  <li>You can remove a phone from your account in the Account screen, and sign out at any time. Signing out keeps your classes on that phone.</li>
  <li>To delete your account details and saved progress, or to ask for any other data about you to be removed or sent to you, email <a href="mailto:${EMAIL}">${EMAIL}</a>. We will answer within 30 days.</li>
  <li>If you only join with a nickname, clearing this site's data in your browser removes your access to the class on that phone. Ask an owner to remove anything you uploaded.</li>
</ul>

<h2>What we do not do</h2>
<ul>
  <li>We do not sell your data.</li>
  <li>We do not show ads.</li>
  <li>We do not use advertising or tracking tools, and we do not build a profile of you.</li>
</ul>

<h2>Cookies and local storage</h2>
<p>Lectio does not use cookies. It uses your browser's local storage to remember things on your own phone: your class and access code, your display name, your device name, the service address, whether you dismissed the sign-in reminder, and which account you signed in with. It also keeps the app's own files, and study packs you choose to download, so Lectio can open without a connection. Clearing site data in your browser removes all of this.</p>

<h2>Children</h2>
<p>Lectio is meant for students in higher education and for older learners. If you are under 16, ask a parent or teacher before you use it.</p>

<h2>Changes</h2>
<p>If we change this page in a way that matters, we will update the date at the top. The latest version is always at this address.</p>
`,
};

const terms = {
  slug: 'terms',
  title: 'Terms of use',
  lede: 'These are the simple rules for using Lectio. By opening a class or signing in, you agree to them.',
  body: `
<h2>What Lectio is</h2>
<p>Lectio is a product by its makers. It helps a class turn lecture recordings and board photos into one shared record with notes and practice questions. It is a study aid and does not replace your lecturer, your course materials or your own checking.</p>

<h2>Record only with consent</h2>
<ul>
  <li>Ask your lecturer before you record a class, and follow your school's rules about recording.</li>
  <li>Do not record or upload private conversations, or people who have not agreed to be recorded.</li>
  <li>If someone asks you to remove a recording of them, tell the class owner, who can delete it.</li>
</ul>

<h2>Acceptable use</h2>
<ul>
  <li>Use Lectio for learning. Do not upload anything illegal, harmful, hateful, or that you do not have the right to share.</li>
  <li>Do not try to break into other classes, overload the service, or get around its limits.</li>
  <li>Do not pretend to be someone else, or use another person's name to mislead the class.</li>
  <li>Do not share a class invitation with people who are not meant to be in the class.</li>
</ul>

<h2>Class owners</h2>
<p>The person who creates a class is its owner. Owners are responsible for who they invite, for the roles they give, and for what is kept in their class. Owners can delete lessons and the class. We may remove content or close a class that breaks these terms.</p>

<h2>Your content</h2>
<ul>
  <li>You keep ownership of what you upload. You must have the right to upload it.</li>
  <li>You give Lectio permission to store it, process it (including with an artificial intelligence provider) and show it to the people in your class, only to run the service.</li>
  <li>Notes and questions are generated by software and can be wrong. Check them against the lesson source before you rely on them for an exam or an assignment.</li>
</ul>

<h2>Your account</h2>
<p>An account is optional. If you sign in, keep your Google account secure. One account can be used on up to 3 phones or browsers. You can stop using Lectio at any time, and you can ask us to delete your account details by email.</p>

<h2>No warranty</h2>
<p>Lectio is provided as it is. We work to keep it available and accurate, but we do not promise that it will always work, be free of mistakes, or keep every file forever. Keep your own copies of anything important. To the extent the law allows, we are not responsible for losses that come from using Lectio.</p>

<h2>Changes</h2>
<p>We may change these terms or the service. If a change matters, we will update the date at the top. If you keep using Lectio after that, you accept the new terms.</p>

<h2>Contact</h2>
<p>Questions or problems: <a href="mailto:${EMAIL}">${EMAIL}</a>. Read how we handle data in the <a href="/privacy">privacy page</a>.</p>
`,
};

function page(doc) {
  const other = doc.slug === 'privacy' ? { href: '/terms', label: 'Terms of use' } : { href: '/privacy', label: 'Privacy' };
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="theme-color" content="#f2efe9" />
  <meta name="description" content="${doc.lede}" />
  <title>${doc.title} | Lectio</title>
  <link rel="icon" href="/favicon.svg" type="image/svg+xml" />
  <link rel="preload" href="/fonts/AtkinsonHyperlegibleNext-roman-latin.woff2" as="font" type="font/woff2" crossorigin />
  <link rel="stylesheet" href="/src/styles.css" />
  <link rel="stylesheet" href="/src/legal.css" />
</head>
<body class="legal-body">
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="coco-header">
    <a class="coco-brand" href="/">
      <span class="sr-only">Lectio home</span><span aria-hidden="true">LECTI</span>
      <svg viewBox="0 0 54 46" aria-hidden="true"><ellipse cx="27" cy="23" rx="23" ry="10" transform="rotate(-27 27 23)"/><ellipse cx="27" cy="23" rx="17" ry="7" transform="rotate(-27 27 23)"/><path d="M12 24h3l2-7 3 15 3-20 3 17 3-9 3 7 3-4 3 1"/></svg>
    </a>
    <div class="coco-header-actions"><a class="legal-back" href="/">Back to Lectio</a></div>
  </header>
  <main id="main-content" class="legal" tabindex="-1">
    <p class="coco-kicker">Lectio</p>
    <h1>${doc.title}</h1>
    <p class="legal-lede">${doc.lede}</p>
    <p class="legal-date">Last updated ${UPDATED}</p>
${doc.body}
  </main>
  <footer class="coco-footer">
    <a class="coco-brand" href="/"><span class="sr-only">Lectio home</span><span aria-hidden="true">LECTI</span><svg viewBox="0 0 54 46" aria-hidden="true"><ellipse cx="27" cy="23" rx="23" ry="10" transform="rotate(-27 27 23)"/><ellipse cx="27" cy="23" rx="17" ry="7" transform="rotate(-27 27 23)"/><path d="M12 24h3l2-7 3 15 3-20 3 17 3-9 3 7 3-4 3 1"/></svg></a>
    <p>One class record. Notes you can check.</p>
    <nav class="coco-footer-links" aria-label="Legal"><a href="${other.href}">${other.label}</a></nav>
  </footer>
</body>
</html>
`;
}

for (const doc of [privacy, terms]) {
  const html = page(doc);
  fs.writeFileSync(path.join(root, `${doc.slug}.html`), html);
  fs.mkdirSync(path.join(root, doc.slug), { recursive: true });
  fs.writeFileSync(path.join(root, doc.slug, 'index.html'), html);
}
console.log('wrote privacy and terms');
