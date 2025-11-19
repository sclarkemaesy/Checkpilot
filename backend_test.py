#!/usr/bin/env python3

import requests
import sys
import json
from datetime import datetime

class ExitTicketAPITester:
    def __init__(self, base_url="https://teacherplenaries.preview.emergentagent.com"):
        self.base_url = base_url
        self.api_url = f"{base_url}/api"
        self.session_token = "test_session_1763554941943"  # From auth setup
        self.tests_run = 0
        self.tests_passed = 0
        self.test_results = []

    def run_test(self, name, method, endpoint, expected_status, data=None, params=None):
        """Run a single API test"""
        url = f"{self.api_url}/{endpoint}"
        headers = {
            'Content-Type': 'application/json',
            'Authorization': f'Bearer {self.session_token}'
        }

        self.tests_run += 1
        print(f"\n🔍 Testing {name}...")
        
        try:
            if method == 'GET':
                response = requests.get(url, headers=headers, params=params)
            elif method == 'POST':
                response = requests.post(url, json=data, headers=headers, params=params)
            elif method == 'PUT':
                response = requests.put(url, json=data, headers=headers)
            elif method == 'DELETE':
                response = requests.delete(url, headers=headers)

            success = response.status_code == expected_status
            if success:
                self.tests_passed += 1
                print(f"✅ Passed - Status: {response.status_code}")
                try:
                    response_data = response.json() if response.text else {}
                except:
                    response_data = {}
            else:
                print(f"❌ Failed - Expected {expected_status}, got {response.status_code}")
                print(f"   Response: {response.text[:200]}")
                response_data = {}

            self.test_results.append({
                "test": name,
                "method": method,
                "endpoint": endpoint,
                "expected_status": expected_status,
                "actual_status": response.status_code,
                "success": success,
                "response_preview": response.text[:100] if response.text else ""
            })

            return success, response_data

        except Exception as e:
            print(f"❌ Failed - Error: {str(e)}")
            self.test_results.append({
                "test": name,
                "method": method,
                "endpoint": endpoint,
                "expected_status": expected_status,
                "actual_status": "ERROR",
                "success": False,
                "error": str(e)
            })
            return False, {}

    def test_auth_endpoints(self):
        """Test authentication endpoints"""
        print("\n=== TESTING AUTHENTICATION ===")
        
        # Test get current user
        success, user_data = self.run_test(
            "Get Current User",
            "GET",
            "auth/me",
            200
        )
        
        if success:
            print(f"   User: {user_data.get('name')} ({user_data.get('email')})")
            print(f"   Subscription: {user_data.get('subscription_status')}")
        
        return success

    def test_subscription_endpoints(self):
        """Test subscription endpoints"""
        print("\n=== TESTING SUBSCRIPTION ===")
        
        # Get subscription plans
        success1, plans = self.run_test(
            "Get Subscription Plans",
            "GET",
            "subscriptions/plans",
            200
        )
        
        if success1 and plans:
            print(f"   Found {len(plans)} plans")
        
        return success1

    def test_question_bank_endpoints(self):
        """Test question bank endpoints"""
        print("\n=== TESTING QUESTION BANK ===")
        
        # Get questions (initially empty)
        success1, questions = self.run_test(
            "Get Questions (Empty)",
            "GET",
            "questions",
            200
        )
        
        # Create a test question manually
        test_question = {
            "year": "Year 07",
            "topic": "States of Matter",
            "subtopic": "Changes in state",
            "exam_board": "WJEC",
            "questions": [
                "What happens to particles when a solid melts?",
                "Explain the process of evaporation",
                "Why does ice float on water?",
                "Complete: Water changes from liquid to gas by ___",
                "Calculate the energy needed to melt 100g of ice",
                "Draw a diagram showing particle arrangement in a solid"
            ],
            "answers": [
                "Particles gain energy and move more freely",
                "Particles at surface gain enough energy to escape",
                "Ice is less dense than water",
                "evaporation",
                "33,400 J (using latent heat of fusion)",
                "Particles arranged in regular pattern, close together"
            ],
            "can_statements": [
                "Can describe particle behavior in different states",
                "Can explain changes of state",
                "Can calculate energy changes",
                "Can draw particle diagrams",
                "Can use scientific vocabulary correctly"
            ]
        }
        
        success2, created_question = self.run_test(
            "Create Question Manually",
            "POST",
            "questions",
            200,
            data=test_question
        )
        
        question_id = None
        if success2 and created_question:
            question_id = created_question.get('id')
            print(f"   Created question ID: {question_id}")
        
        # Get questions again (should have 1)
        success3, questions_after = self.run_test(
            "Get Questions (After Creation)",
            "GET",
            "questions",
            200
        )
        
        if success3:
            print(f"   Found {len(questions_after)} questions")
        
        # Test AI generation
        ai_request = {
            "year": "Year 08",
            "topic": "Forces and Motion",
            "subtopic": "Speed and velocity",
            "exam_board": "AQA"
        }
        
        success4, ai_question = self.run_test(
            "Generate Questions with AI",
            "POST",
            "questions/generate",
            200,
            data=ai_request
        )
        
        ai_question_id = None
        if success4 and ai_question:
            ai_question_id = ai_question.get('id')
            print(f"   AI generated question ID: {ai_question_id}")
        
        # Test filtering
        success5, filtered = self.run_test(
            "Filter Questions by Year",
            "GET",
            "questions",
            200,
            params={"year": "Year 07"}
        )
        
        # Test delete (clean up)
        if question_id:
            success6, _ = self.run_test(
                "Delete Question",
                "DELETE",
                f"questions/{question_id}",
                200
            )
        else:
            success6 = False
        
        return all([success1, success2, success3, success4, success5, success6])

    def test_exit_ticket_endpoints(self):
        """Test exit ticket generation"""
        print("\n=== TESTING EXIT TICKET GENERATION ===")
        
        # First create a question to generate from
        test_question = {
            "year": "Year 09",
            "topic": "Energy",
            "subtopic": "Kinetic and potential energy",
            "exam_board": "OCR",
            "questions": [
                "What is kinetic energy?",
                "Give an example of potential energy",
                "How does height affect potential energy?",
                "Write the formula for kinetic energy",
                "Calculate KE for mass 5kg, velocity 10m/s",
                "Draw an energy transfer diagram"
            ],
            "answers": [
                "Energy of moving objects",
                "Gravitational, elastic, chemical",
                "Higher position = more PE",
                "KE = ½mv²",
                "250 J",
                "Diagram showing energy transformations"
            ],
            "can_statements": [
                "Can define kinetic energy",
                "Can identify types of potential energy",
                "Can use energy formulas",
                "Can calculate energy values",
                "Can draw energy diagrams"
            ]
        }
        
        success1, question = self.run_test(
            "Create Question for Ticket",
            "POST",
            "questions",
            200,
            data=test_question
        )
        
        # Generate exit ticket
        ticket_request = {
            "year": "Year 09",
            "topic": "Energy",
            "subtopic": "Kinetic and potential energy",
            "exam_board": "OCR"
        }
        
        success2, ticket = self.run_test(
            "Generate Exit Ticket",
            "POST",
            "exit-tickets/generate",
            200,
            data=ticket_request
        )
        
        ticket_id = None
        if success2 and ticket:
            ticket_id = ticket.get('id')
            print(f"   Generated ticket ID: {ticket_id}")
        
        # Get exit tickets
        success3, tickets = self.run_test(
            "Get Exit Tickets",
            "GET",
            "exit-tickets",
            200
        )
        
        if success3:
            print(f"   Found {len(tickets)} tickets")
        
        # Get specific ticket
        success4 = True
        if ticket_id:
            success4, ticket_detail = self.run_test(
                "Get Specific Ticket",
                "GET",
                f"exit-tickets/{ticket_id}",
                200
            )
        
        return all([success1, success2, success3, success4])

    def test_filter_endpoints(self):
        """Test filter endpoints"""
        print("\n=== TESTING FILTER ENDPOINTS ===")
        
        success1, years = self.run_test(
            "Get Years Filter",
            "GET",
            "filters/years",
            200
        )
        
        success2, topics = self.run_test(
            "Get Topics Filter",
            "GET",
            "filters/topics",
            200
        )
        
        success3, subtopics = self.run_test(
            "Get Subtopics Filter",
            "GET",
            "filters/subtopics",
            200
        )
        
        success4, exam_boards = self.run_test(
            "Get Exam Boards Filter",
            "GET",
            "filters/exam-boards",
            200
        )
        
        return all([success1, success2, success3, success4])

    def run_all_tests(self):
        """Run all test suites"""
        print("🚀 Starting Exit Ticket API Tests")
        print(f"Base URL: {self.base_url}")
        print(f"Session Token: {self.session_token}")
        
        # Test authentication first
        auth_success = self.test_auth_endpoints()
        if not auth_success:
            print("\n❌ Authentication failed - stopping tests")
            return False
        
        # Run all test suites
        subscription_success = self.test_subscription_endpoints()
        question_success = self.test_question_bank_endpoints()
        ticket_success = self.test_exit_ticket_endpoints()
        filter_success = self.test_filter_endpoints()
        
        # Print summary
        print(f"\n📊 Test Summary:")
        print(f"Tests run: {self.tests_run}")
        print(f"Tests passed: {self.tests_passed}")
        print(f"Success rate: {(self.tests_passed/self.tests_run)*100:.1f}%")
        
        # Print detailed results
        print(f"\n📋 Detailed Results:")
        for result in self.test_results:
            status = "✅" if result["success"] else "❌"
            print(f"{status} {result['test']} - {result['actual_status']}")
        
        overall_success = self.tests_passed == self.tests_run
        
        if overall_success:
            print("\n🎉 All tests passed!")
        else:
            failed_tests = [r for r in self.test_results if not r["success"]]
            print(f"\n⚠️  {len(failed_tests)} tests failed:")
            for test in failed_tests:
                print(f"   - {test['test']}: {test.get('error', 'Status ' + str(test['actual_status']))}")
        
        return overall_success

def main():
    tester = ExitTicketAPITester()
    success = tester.run_all_tests()
    return 0 if success else 1

if __name__ == "__main__":
    sys.exit(main())