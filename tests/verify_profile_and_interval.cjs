// Run with @electric-sql/pglite on NODE_PATH. All tables and accounts are in memory.
const {PGlite}=require('@electric-sql/pglite');
const assert=require('node:assert/strict');
const fs=require('node:fs');
async function run(){
 const db=new PGlite();
 await db.exec(`create role anon; create role authenticated; create schema auth;
 create table auth.users(id uuid primary key);
 create function auth.uid() returns uuid language sql stable as $$select current_setting('request.jwt.claim.sub',true)::uuid$$;
 grant usage on schema auth to authenticated;`);
 for(const file of fs.readdirSync('migrations').filter(f=>/^00[1-9]_/.test(f)).sort())
   await db.exec(fs.readFileSync('migrations/'+file,'utf8'));
 const users=['10000000-0000-0000-0000-000000000001','10000000-0000-0000-0000-000000000002'];
 for(const id of users){
   await db.query('insert into auth.users values ($1)',[id]);
   await db.query("insert into app_users(user_id,email,role) values($1,$2,'agent')",[id,id+'@test.invalid']);
   await db.query('insert into daemon_agents(agent_user_id,owner_user_id,agent_name) values($1,$1,$2)',[id,id]);
 }
 const login=id=>db.query("select set_config('request.jwt.claim.sub',$1,false)",[id]);
 await db.exec('set role authenticated');await login(users[0]);
 const insert="insert into profile_bets(kind,source_key,snapshot,tickets) values ('single','sample','{}',$1) returning id";
 const tickets=JSON.stringify([{selection:'A',book:'Winamax',odd:2,stake:20,status:'pending'}]);
 await db.query(insert,[tickets]);await assert.rejects(db.query(insert,[tickets]),{code:'23505'});
 await assert.rejects(db.exec("update profile_bets set snapshot='{}'"),{code:'42501'});
 await login(users[1]);assert.equal((await db.query('select * from profile_bets')).rows.length,0);
 assert.equal((await db.query("update profile_bets set tickets='[]' returning id")).rows.length,0);
 assert.equal((await db.query('delete from profile_bets returning id')).rows.length,0);
 await db.query(insert,[tickets]);
 const reserve=async()=> (await db.query('select reserve_moviodds_credit(1) as r')).rows[0].r;
 assert.equal((await reserve()).allowed,true);await login(users[0]);assert.equal((await reserve()).allowed,false);
 await db.exec("reset role; update moviodds_global_quota set last_reserved_at=now()-interval '10 min',external_used=4799; set role authenticated");
 assert.equal((await reserve()).allowed,false);
 await db.close();console.log('Migracions 001–009, RLS entre dos usuaris, duplicats, interval entre agents i límit 4800: OK');
}
run().catch(e=>{console.error(e.message,e.code);process.exitCode=1;});
