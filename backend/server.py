from fastapi import FastAPI, APIRouter, HTTPException, Request, Response, Depends, Header
from fastapi.responses import JSONResponse
from dotenv import load_dotenv
from starlette.middleware.cors import CORSMiddleware
from motor.motor_asyncio import AsyncIOMotorClient
import os
import logging
from pathlib import Path
from pydantic import BaseModel, Field, ConfigDict
from typing import List, Optional, Dict, Any
import uuid
from datetime import datetime, timezone, timedelta
from emergentintegrations.llm.chat import LlmChat, UserMessage
from emergentintegrations.payments.stripe.checkout import StripeCheckout, CheckoutSessionResponse, CheckoutStatusResponse, CheckoutSessionRequest
import random

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / '.env')

# MongoDB connection
mongo_url = os.environ['MONGO_URL']
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ['DB_NAME']]

# Create the main app
app = FastAPI()
api_router = APIRouter(prefix="/api")

logger = logging.getLogger(__name__)

# ==================== MODELS ====================

class User(BaseModel):
    id: str = Field(default_factory=lambda: f"user-{uuid.uuid4()}")
    email: str
    name: str
    picture: Optional[str] = None
    subscription_status: str = "trial"  # trial, active, expired
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class UserSession(BaseModel):
    user_id: str
    session_token: str
    expires_at: datetime
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class SessionData(BaseModel):
    id: str
    email: str
    name: str
    picture: str
    session_token: str

class Question(BaseModel):
    id: str = Field(default_factory=lambda: f"q-{uuid.uuid4()}")
    user_id: str
    year: str
    topic: str
    subtopic: str
    exam_board: str
    questions: List[str]  # 6 questions
    answers: List[str]  # 6 answers
    can_statements: List[str]  # 5 CAN statements
    image_url: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class QuestionCreate(BaseModel):
    year: str
    topic: str
    subtopic: str
    exam_board: str
    questions: Optional[List[str]] = None
    answers: Optional[List[str]] = None
    can_statements: Optional[List[str]] = None
    image_url: Optional[str] = None

class AIGenerateRequest(BaseModel):
    year: str
    topic: str
    subtopic: str
    exam_board: str

class ExitTicket(BaseModel):
    id: str = Field(default_factory=lambda: f"ticket-{uuid.uuid4()}")
    user_id: str
    year: str
    topic: str
    subtopic: str
    exam_board: str
    questions: List[Dict[str, str]]  # [{"q": "...", "a": "..."}]
    can_statements: List[str]
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class ExitTicketGenerate(BaseModel):
    year: str
    topic: str
    subtopic: Optional[str] = None
    exam_board: Optional[str] = None

class Subscription(BaseModel):
    id: str = Field(default_factory=lambda: f"sub-{uuid.uuid4()}")
    user_id: str
    plan_type: str  # monthly, yearly
    status: str  # active, cancelled, expired
    payment_method: str  # stripe, paypal
    expires_at: datetime
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class PaymentTransaction(BaseModel):
    id: str = Field(default_factory=lambda: f"pay-{uuid.uuid4()}")
    user_id: str
    session_id: str
    amount: float
    currency: str
    payment_method: str
    payment_status: str
    metadata: Dict[str, Any]
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

class SubscriptionPlan(BaseModel):
    id: str
    name: str
    price: float
    duration_days: int
    features: List[str]

# ==================== AUTH HELPERS ====================

async def get_current_user(request: Request, authorization: Optional[str] = Header(None)) -> User:
    """Get current user from session token (cookie or header)"""
    session_token = None
    
    # Try cookie first
    session_token = request.cookies.get("session_token")
    
    # Fallback to Authorization header
    if not session_token and authorization:
        if authorization.startswith("Bearer "):
            session_token = authorization[7:]
    
    if not session_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    
    # Check session
    session = await db.user_sessions.find_one({"session_token": session_token})
    if not session:
        raise HTTPException(status_code=401, detail="Invalid session")
    
    # Check expiry
    expires_at = session["expires_at"]
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at < datetime.now(timezone.utc):
        raise HTTPException(status_code=401, detail="Session expired")
    
    # Get user
    user_doc = await db.users.find_one({"id": session["user_id"]})
    if not user_doc:
        raise HTTPException(status_code=401, detail="User not found")
    
    user_doc.pop("_id", None)
    return User(**user_doc)

async def check_subscription(user: User):
    """Check if user has active subscription"""
    if user.subscription_status != "active":
        raise HTTPException(status_code=403, detail="Active subscription required")

# ==================== AUTH ENDPOINTS ====================

@api_router.post("/auth/session")
async def create_session(request: Request, response: Response):
    """Process session_id from Emergent Auth"""
    body = await request.json()
    session_id = body.get("session_id")
    
    if not session_id:
        raise HTTPException(status_code=400, detail="session_id required")
    
    # Fetch user data from Emergent Auth
    import aiohttp
    async with aiohttp.ClientSession() as client:
        headers = {"X-Session-ID": session_id}
        async with client.get(
            "https://demobackend.emergentagent.com/auth/v1/env/oauth/session-data",
            headers=headers
        ) as resp:
            if resp.status != 200:
                raise HTTPException(status_code=401, detail="Invalid session_id")
            data = await resp.json()
    
    # Check if user exists
    existing_user = await db.users.find_one({"email": data["email"]})
    
    if existing_user:
        user = User(**{k: v for k, v in existing_user.items() if k != "_id"})
    else:
        # Create new user
        user = User(
            email=data["email"],
            name=data["name"],
            picture=data.get("picture"),
            subscription_status="trial"
        )
        await db.users.insert_one(user.model_dump())
    
    # Create session
    session_token = data["session_token"]
    expires_at = datetime.now(timezone.utc) + timedelta(days=7)
    
    session = UserSession(
        user_id=user.id,
        session_token=session_token,
        expires_at=expires_at
    )
    await db.user_sessions.insert_one(session.model_dump())
    
    # Set cookie
    response.set_cookie(
        key="session_token",
        value=session_token,
        httponly=True,
        secure=True,
        samesite="none",
        max_age=7*24*60*60,
        path="/"
    )
    
    return {
        "user": user.model_dump(),
        "session_token": session_token
    }

@api_router.get("/auth/me")
async def get_me(user: User = Depends(get_current_user)):
    return user

@api_router.post("/auth/logout")
async def logout(request: Request, response: Response, user: User = Depends(get_current_user)):
    session_token = request.cookies.get("session_token")
    if session_token:
        await db.user_sessions.delete_one({"session_token": session_token})
    response.delete_cookie("session_token")
    return {"message": "Logged out"}

# ==================== SUBSCRIPTION ENDPOINTS ====================

# Define subscription plans
SUBSCRIPTION_PLANS = {
    "monthly": SubscriptionPlan(
        id="monthly",
        name="Monthly Plan",
        price=9.99,
        duration_days=30,
        features=["Unlimited question generation", "Unlimited exit tickets", "PDF export", "Priority support"]
    ),
    "yearly": SubscriptionPlan(
        id="yearly",
        name="Yearly Plan",
        price=99.99,
        duration_days=365,
        features=["Unlimited question generation", "Unlimited exit tickets", "PDF export", "Priority support", "2 months free"]
    )
}

@api_router.get("/subscriptions/plans")
async def get_plans():
    return list(SUBSCRIPTION_PLANS.values())

@api_router.post("/subscriptions/checkout/stripe")
async def create_stripe_checkout(request: Request, plan_id: str, user: User = Depends(get_current_user)):
    """Create Stripe checkout session"""
    if plan_id not in SUBSCRIPTION_PLANS:
        raise HTTPException(status_code=400, detail="Invalid plan")
    
    plan = SUBSCRIPTION_PLANS[plan_id]
    
    # Get origin from request
    origin = request.headers.get("origin") or str(request.base_url).rstrip("/")
    
    # Initialize Stripe
    api_key = os.environ.get("STRIPE_API_KEY")
    webhook_url = f"{origin}/api/webhook/stripe"
    stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
    
    # Create checkout session
    success_url = f"{origin}/subscription/success?session_id={{{{CHECKOUT_SESSION_ID}}}}"
    cancel_url = f"{origin}/subscription"
    
    checkout_request = CheckoutSessionRequest(
        amount=plan.price,
        currency="usd",
        success_url=success_url,
        cancel_url=cancel_url,
        metadata={
            "user_id": user.id,
            "plan_id": plan_id,
            "payment_method": "stripe"
        }
    )
    
    session = await stripe_checkout.create_checkout_session(checkout_request)
    
    # Create payment transaction
    transaction = PaymentTransaction(
        user_id=user.id,
        session_id=session.session_id,
        amount=plan.price,
        currency="usd",
        payment_method="stripe",
        payment_status="pending",
        metadata={"plan_id": plan_id}
    )
    await db.payment_transactions.insert_one(transaction.model_dump())
    
    return {"url": session.url, "session_id": session.session_id}

@api_router.get("/subscriptions/status/{session_id}")
async def check_payment_status(request: Request, session_id: str, user: User = Depends(get_current_user)):
    """Check payment status and update subscription"""
    # Get transaction
    transaction = await db.payment_transactions.find_one({"session_id": session_id})
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaction not found")
    
    # If already processed, return status
    if transaction["payment_status"] == "completed":
        return {"status": "completed", "message": "Subscription already activated"}
    
    # Check with Stripe
    api_key = os.environ.get("STRIPE_API_KEY")
    webhook_url = f"{str(request.base_url).rstrip('/')}/api/webhook/stripe"
    stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
    
    status = await stripe_checkout.get_checkout_status(session_id)
    
    if status.payment_status == "paid":
        # Update transaction
        await db.payment_transactions.update_one(
            {"session_id": session_id},
            {"$set": {"payment_status": "completed"}}
        )
        
        # Activate subscription
        plan_id = transaction["metadata"]["plan_id"]
        plan = SUBSCRIPTION_PLANS[plan_id]
        
        expires_at = datetime.now(timezone.utc) + timedelta(days=plan.duration_days)
        
        subscription = Subscription(
            user_id=user.id,
            plan_type=plan_id,
            status="active",
            payment_method="stripe",
            expires_at=expires_at
        )
        await db.subscriptions.insert_one(subscription.model_dump())
        
        # Update user
        await db.users.update_one(
            {"id": user.id},
            {"$set": {"subscription_status": "active"}}
        )
        
        return {"status": "completed", "message": "Subscription activated"}
    
    return {"status": status.payment_status, "message": "Payment pending"}

@api_router.post("/webhook/stripe")
async def stripe_webhook(request: Request):
    """Handle Stripe webhooks"""
    body = await request.body()
    signature = request.headers.get("Stripe-Signature")
    
    api_key = os.environ.get("STRIPE_API_KEY")
    webhook_url = f"{str(request.base_url).rstrip('/')}/api/webhook/stripe"
    stripe_checkout = StripeCheckout(api_key=api_key, webhook_url=webhook_url)
    
    try:
        webhook_response = await stripe_checkout.handle_webhook(body, signature)
        logger.info(f"Webhook received: {webhook_response.event_type}")
        return {"status": "success"}
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        raise HTTPException(status_code=400, detail="Webhook validation failed")

# ==================== QUESTION BANK ENDPOINTS ====================

@api_router.get("/questions")
async def get_questions(
    year: Optional[str] = None,
    topic: Optional[str] = None,
    subtopic: Optional[str] = None,
    user: User = Depends(get_current_user)
):
    await check_subscription(user)
    
    query = {"user_id": user.id}
    if year:
        query["year"] = year
    if topic:
        query["topic"] = topic
    if subtopic:
        query["subtopic"] = subtopic
    
    questions = await db.question_bank.find(query, {"_id": 0}).to_list(1000)
    return questions

@api_router.post("/questions")
async def create_question(question: QuestionCreate, user: User = Depends(get_current_user)):
    await check_subscription(user)
    
    # Default empty arrays if not provided
    q = Question(
        user_id=user.id,
        year=question.year,
        topic=question.topic,
        subtopic=question.subtopic,
        exam_board=question.exam_board,
        questions=question.questions or [""] * 6,
        answers=question.answers or [""] * 6,
        can_statements=question.can_statements or [""] * 5,
        image_url=question.image_url
    )
    
    await db.question_bank.insert_one(q.model_dump())
    return q

@api_router.put("/questions/{question_id}")
async def update_question(question_id: str, question: QuestionCreate, user: User = Depends(get_current_user)):
    await check_subscription(user)
    
    existing = await db.question_bank.find_one({"id": question_id, "user_id": user.id})
    if not existing:
        raise HTTPException(status_code=404, detail="Question not found")
    
    update_data = question.model_dump(exclude_unset=True)
    await db.question_bank.update_one(
        {"id": question_id},
        {"$set": update_data}
    )
    
    return {"message": "Question updated"}

@api_router.delete("/questions/{question_id}")
async def delete_question(question_id: str, user: User = Depends(get_current_user)):
    await check_subscription(user)
    
    result = await db.question_bank.delete_one({"id": question_id, "user_id": user.id})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Question not found")
    
    return {"message": "Question deleted"}

@api_router.post("/questions/generate")
async def generate_questions_ai(req: AIGenerateRequest, user: User = Depends(get_current_user)):
    """Generate questions using OpenAI GPT-5"""
    await check_subscription(user)
    
    api_key = os.environ.get("EMERGENT_LLM_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="AI key not configured")
    
    # Determine question types
    mc_probability = 0.25
    levels = ['Easy', 'Medium', 'Difficult']
    level_types = {}
    for level in levels:
        level_types[level] = 'MC' if random.random() < mc_probability else 'ShortAnswer'
    
    literacy_types = ['punctuation', 'spelling', 'grammar', 'fill-in-the-gap', 'word choice']
    literacy_type = random.choice(literacy_types)
    
    prompt = f"""
You are a {req.exam_board} teacher creating 6 curriculum-aligned exit ticket questions for KS3/KS4 students.

For Easy, Medium, Difficult questions:
- Easy: {level_types['Easy']}
- Medium: {level_types['Medium']}
- Difficult: {level_types['Difficult']}

Literacy: Short-answer focused on {literacy_type}.
Numeracy: Short-answer using age-appropriate science maths.
Visual: Describe or illustrate a concept related to this sub-topic.

Questions must match Year {req.year}, Topic: "{req.topic}", Sub-topic: "{req.subtopic}".

Respond ONLY in valid JSON format:
{{
  "Easy": {{"q": "...", "options": {{...}}, "correct": "..."}},
  "Medium": {{"q": "...", "options": {{...}}, "correct": "..."}},
  "Difficult": {{"q": "...", "options": {{...}}, "correct": "..."}},
  "Literacy": {{"q": "...", "a": "..."}},
  "Numeracy": {{"q": "...", "a": "..."}},
  "Visual": {{"q": "...", "a": "..."}},
  "CAN": [
    "Can statement 1",
    "Can statement 2",
    "Can statement 3",
    "Can statement 4",
    "Can statement 5"
  ]
}}
Randomize correct answers for multiple-choice, keep short-answer answers concise.
"""
    
    try:
        # Call OpenAI GPT-5 via emergentintegrations
        chat = LlmChat(
            api_key=api_key,
            session_id=f"generate-{user.id}-{uuid.uuid4()}",
            system_message="You are an expert educational content creator specializing in creating assessment questions."
        ).with_model("openai", "gpt-5")
        
        user_message = UserMessage(text=prompt)
        response = await chat.send_message(user_message)
        
        # Parse JSON response
        import json
        # Remove markdown code blocks if present
        cleaned = response.strip()
        if cleaned.startswith("```json"):
            cleaned = cleaned[7:]
        if cleaned.startswith("```"):
            cleaned = cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3]
        cleaned = cleaned.strip()
        
        data = json.loads(cleaned)
        
        # Format questions and answers
        questions = []
        answers = []
        
        for level in ['Easy', 'Medium', 'Difficult', 'Literacy', 'Numeracy', 'Visual']:
            q_obj = data.get(level, {})
            is_mc = 'options' in q_obj and q_obj['options']
            
            if is_mc:
                options_text = '\n'.join([f"{k}. {v}" for k, v in q_obj['options'].items()])
                question_text = f"{q_obj.get('q', '')}\n\n{options_text}".strip()
                correct_key = q_obj.get('correct', '')
                answer_text = q_obj['options'].get(correct_key, '')
            else:
                question_text = q_obj.get('q', '')
                answer_text = q_obj.get('a', '') or q_obj.get('correct', '')
            
            questions.append(question_text)
            answers.append(answer_text)
        
        # Extract CAN statements
        can_statements = data.get('CAN', [])
        # Remove "I can" prefix if present
        can_statements = [can.replace('I can', 'Can').replace('I Can', 'Can') for can in can_statements]
        
        # Create question record
        question = Question(
            user_id=user.id,
            year=req.year,
            topic=req.topic,
            subtopic=req.subtopic,
            exam_board=req.exam_board,
            questions=questions,
            answers=answers,
            can_statements=can_statements
        )
        
        await db.question_bank.insert_one(question.model_dump())
        
        return question
        
    except json.JSONDecodeError as e:
        logger.error(f"JSON parse error: {e}")
        logger.error(f"Response: {response}")
        raise HTTPException(status_code=500, detail="Failed to parse AI response")
    except Exception as e:
        logger.error(f"AI generation error: {e}")
        raise HTTPException(status_code=500, detail=f"AI generation failed: {str(e)}")

# ==================== EXIT TICKET ENDPOINTS ====================

@api_router.post("/exit-tickets/generate")
async def generate_exit_ticket(req: ExitTicketGenerate, user: User = Depends(get_current_user)):
    """Generate exit ticket from question bank"""
    await check_subscription(user)
    
    # Build query
    query = {"user_id": user.id, "year": req.year, "topic": req.topic}
    if req.subtopic:
        query["subtopic"] = req.subtopic
    if req.exam_board:
        query["exam_board"] = req.exam_board
    
    # Get all matching questions
    all_questions = await db.question_bank.find(query, {"_id": 0}).to_list(1000)
    
    if not all_questions:
        raise HTTPException(status_code=404, detail="No questions found matching criteria")
    
    # Pick random question set
    selected = random.choice(all_questions)
    
    # Format for exit ticket (pick 5 questions)
    ticket_questions = []
    question_types = ['Easy', 'Medium', 'Literacy', 'Numeracy', 'Visual']
    
    for idx, qtype in enumerate(question_types):
        ticket_questions.append({
            "type": qtype,
            "q": selected["questions"][idx] if idx < len(selected["questions"]) else "",
            "a": selected["answers"][idx] if idx < len(selected["answers"]) else ""
        })
    
    # Create exit ticket
    ticket = ExitTicket(
        user_id=user.id,
        year=req.year,
        topic=req.topic,
        subtopic=req.subtopic or "",
        exam_board=req.exam_board or "",
        questions=ticket_questions,
        can_statements=selected.get("can_statements", [])
    )
    
    await db.exit_tickets.insert_one(ticket.model_dump())
    
    return ticket

@api_router.get("/exit-tickets")
async def get_exit_tickets(user: User = Depends(get_current_user)):
    await check_subscription(user)
    tickets = await db.exit_tickets.find({"user_id": user.id}, {"_id": 0}).to_list(100)
    return tickets

@api_router.get("/exit-tickets/{ticket_id}")
async def get_exit_ticket(ticket_id: str, user: User = Depends(get_current_user)):
    await check_subscription(user)
    ticket = await db.exit_tickets.find_one({"id": ticket_id, "user_id": user.id}, {"_id": 0})
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket

# ==================== UTILITY ENDPOINTS ====================

@api_router.get("/filters/years")
async def get_years(user: User = Depends(get_current_user)):
    years = await db.question_bank.distinct("year", {"user_id": user.id})
    return sorted(years)

@api_router.get("/filters/topics")
async def get_topics(year: Optional[str] = None, user: User = Depends(get_current_user)):
    query = {"user_id": user.id}
    if year:
        query["year"] = year
    topics = await db.question_bank.distinct("topic", query)
    return sorted(topics)

@api_router.get("/filters/subtopics")
async def get_subtopics(year: Optional[str] = None, topic: Optional[str] = None, user: User = Depends(get_current_user)):
    query = {"user_id": user.id}
    if year:
        query["year"] = year
    if topic:
        query["topic"] = topic
    subtopics = await db.question_bank.distinct("subtopic", query)
    return sorted(subtopics)

@api_router.get("/filters/exam-boards")
async def get_exam_boards(user: User = Depends(get_current_user)):
    boards = await db.question_bank.distinct("exam_board", {"user_id": user.id})
    return sorted(boards)

# Include the router
app.include_router(api_router)

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get('CORS_ORIGINS', '*').split(','),
    allow_methods=["*"],
    allow_headers=["*"],
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)

@app.on_event("shutdown")
async def shutdown_db_client():
    client.close()