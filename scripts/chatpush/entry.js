// The only parts of the Firebase JS SDK the chat uses (functions/static/chat-push.js): sign in
// with a custom token, kept in memory only, and listen to two Firestore queries. Everything
// else is left out by the bundler. Built by scripts/build-chat-push.sh into
// functions/static/chatpush/firebase.js, where these names sit on one global, FirebaseChat.
export { initializeApp, deleteApp } from "firebase/app";
export { initializeAuth, inMemoryPersistence, signInWithCustomToken, signOut } from "firebase/auth";
export { initializeFirestore, memoryLocalCache, terminate, doc, collection, query, orderBy, limit, onSnapshot } from "firebase/firestore";
